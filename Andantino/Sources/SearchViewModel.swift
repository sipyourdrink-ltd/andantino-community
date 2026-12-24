import AppKit
import Foundation
import SwiftUI

@MainActor
@Observable
final class SearchViewModel {
    private var queryText = ""
    var query: String {
        get { queryText }
        set {
            // `==` takes a composed and a decomposed letter for equal, the index does not.
            guard !newValue.unicodeScalars.elementsEqual(queryText.unicodeScalars) else { return }
            clearSearchResults()
            queryText = newValue
        }
    }
    var results: [SearchHit] = []
    var verdict: String?
    var grounding: [String: Int] = [:]
    /// The query the results belong to; nil before the first search.
    var searchedQuery: String?
    var confidence: MatchConfidence?
    var translation: QueryTranslation?
    /// Near words from the documents for query words that none of them holds.
    var suggestions: [QuerySuggestion] = []
    /// Set when the typed query matched nothing and the same keys read in another
    /// keyboard layout did: the results are for `used`.
    var layoutFix: LayoutFix?
    var isSearching = false
    private var errors = SearchErrors()
    var error: String? { errors.message }
    func dismissError() { errors.dismiss() }
    var serverOnline = false
    var docCount = 0
    var isIndexing = false

    var engineState: EngineState = .starting
    /// Folders the user added, oldest first; kept across launches.
    private(set) var folders: [URL] = []

    private(set) var activeFolder: URL?
    private(set) var readiness: LibraryReadiness?
    private(set) var lastSourceCheck: SourceCheck?
    private var searchGeneration = 0
    @ObservationIgnored private var activeSearch: Task<Void, Never>?
    @ObservationIgnored private(set) var deadlineTask: Task<Void, Never>?
    private let waitForDeadline: @Sendable () async throws -> Void
    private(set) var searchStartedAt: Date?
    private var readinessGeneration = 0
    private var statusGeneration = 0
    private var isSubmittingIndex = false

    var activeScopeTooLarge: Bool {
        readinessBelongsToActiveFolder && readiness?.scopeTooLarge == true
    }

    private var idleReadiness: LibraryReadiness? {
        guard serverOnline, !isSubmittingIndex, !isIndexing,
              let folder = activeFolder, !pendingFolders.contains(folder),
              readinessBelongsToActiveFolder else { return nil }
        return readiness
    }

    var canSearchActiveFolder: Bool { idleReadiness?.permitsSearch == true }
    var activeFolderNeedsRescan: Bool { idleReadiness?.needsRescan == true }

    private var readinessBelongsToActiveFolder: Bool {
        guard let folder = activeFolder, let reported = readiness?.folder else { return false }
        return Self.canonicalFolder(folder).path(percentEncoded: false)
            == Self.canonicalFolder(URL(filePath: reported)).path(percentEncoded: false)
    }

    let engine: Engine
    private let defaults: UserDefaults
    private var client: APIClient?
    private var statusTask: Task<Void, Never>?
    /// The index failure last put in `error`. The server repeats it on every
    /// status poll until the next run, and a dismissed one stays dismissed.
    private var reportedIndexError: String?
    /// Folders waiting for the server: it runs one index job at a time.
    private var pendingFolders: [URL] = []
    /// Lives as long as the app; the model is never released before quit.
    private var terminateObserver: NSObjectProtocol?

    private static let foldersKey = "folders"
    private static let activeFolderKey = "activeFolder"

    init(engine: Engine = Engine(), defaults: UserDefaults = .standard, client: APIClient? = nil,
         waitForDeadline: @escaping @Sendable () async throws -> Void = {
             try await Task.sleep(for: .seconds(APIClient.searchBudget))
         }) {
        self.waitForDeadline = waitForDeadline
        self.engine = engine
        self.defaults = defaults
        self.client = client
        folders = (defaults.stringArray(forKey: Self.foldersKey) ?? [])
            .map { Self.canonicalFolder(URL(filePath: $0, directoryHint: .isDirectory)) }
        let saved = defaults.string(forKey: Self.activeFolderKey)
        activeFolder = folders.first(where: { $0.path(percentEncoded: false) == saved }) ?? folders.last
        terminateObserver = NotificationCenter.default.addObserver(
            forName: NSApplication.willTerminateNotification, object: nil, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated { self?.engine.stop() }
        }
    }

    /// Starts the engine (building its runtime on first launch) and points the
    /// client at the port it bound.
    func startEngine() async {
        engineState = .starting
        client = nil
        do {
            let connection = try await engine.start { [weak self] in self?.engineState = .installing }
            client = APIClient(port: connection.port, credential: connection.credential)
            engineState = .running(port: connection.port)
            await checkStatus()
        } catch {
            engineState = .failed(error.localizedDescription)
        }
    }

    func addFolders(_ urls: [URL]) async {
        let selected = urls.map(Self.canonicalFolder)
        for url in selected where !folders.contains(url) {
            folders.append(url)
            pendingFolders.append(url)
        }
        if let last = selected.last {
            applyActiveFolder(last)
        }
        saveFolders()
        await indexNextPending()
    }

    /// Resolves aliases once so the server and the picker agree on the scope.
    nonisolated static func canonicalFolder(_ url: URL) -> URL {
        let resolved = url.standardizedFileURL.resolvingSymlinksInPath()
        return URL(filePath: resolved.path(percentEncoded: false), directoryHint: .isDirectory)
    }

    /// Folders among items dropped on the window.
    static func folders(among urls: [URL]) -> [URL] {
        urls.filter { (try? $0.resourceValues(forKeys: [.isDirectoryKey]).isDirectory) == true }
            .map(canonicalFolder)
    }

    /// Previously indexed data stays local. The removed scope is no longer queried.
    func removeFolder(_ url: URL) {
        folders.removeAll { $0 == url }
        pendingFolders.removeAll { $0 == url }
        if activeFolder == url {
            applyActiveFolder(folders.last)
        }
        saveFolders()
    }

    func selectFolder(_ url: URL) async {
        guard folders.contains(url) else { return }
        applyActiveFolder(url)
        await refreshReadiness()
    }

    func rescanActiveFolder() async {
        guard let folder = activeFolder, !isIndexing, !pendingFolders.contains(folder) else { return }
        statusGeneration += 1
        invalidateReadiness()
        clearSearchResults()
        lastSourceCheck = nil
        pendingFolders.append(folder)
        await indexNextPending()
    }

    private func applyActiveFolder(_ url: URL?) {
        guard activeFolder != url else { return }
        statusGeneration += 1
        activeFolder = url
        defaults.set(url?.path(percentEncoded: false), forKey: Self.activeFolderKey)
        invalidateReadiness()
        lastSourceCheck = nil
        clearSearchResults()
    }

    private func invalidateSearch() {
        searchGeneration += 1
        deadlineTask?.cancel()
        deadlineTask = nil
        activeSearch?.cancel()
        activeSearch = nil
        searchStartedAt = nil
        isSearching = false
    }

    // Stop the client wait. The local engine may still finish loading its models.
    func stopWaiting() {
        guard isSearching else { return }
        invalidateSearch()
    }

    private func clearSearchResults() {
        invalidateSearch()
        errors.clearMissingSource()
        results = []
        searchedQuery = nil
        layoutFix = nil
        translation = nil
        suggestions = []
        grounding = [:]
        confidence = nil
        verdict = nil
    }

    func authorizeSource(_ hit: SearchHit) -> Bool {
        guard let root = activeFolder else { return false }
        let resolved = hit.fileURL.standardizedFileURL.resolvingSymlinksInPath()
        guard resolved.isFileURL else { return false }
        let base = root.path(percentEncoded: false)
        let prefix = base.hasSuffix("/") ? base : base + "/"
        return resolved.path(percentEncoded: false).hasPrefix(prefix)
    }

    func recordSourceCheck(_ outcome: SourceCheck.Outcome, for folder: URL) {
        guard activeFolder == folder else { return }
        lastSourceCheck = SourceCheck(outcome: outcome, checkedAt: Date())
    }

    private func saveFolders() {
        defaults.set(folders.map { $0.path(percentEncoded: false) }, forKey: Self.foldersKey)
    }

    private func indexNextPending() async {
        guard let client, !isSubmittingIndex, !isIndexing, let next = pendingFolders.first else { return }
        // Retire any status sampled before this POST. Polling resumes after its outcome.
        statusGeneration += 1
        isSubmittingIndex = true
        invalidateReadiness()
        clearSearchResults()
        lastSourceCheck = nil
        defer { isSubmittingIndex = false }
        do {
            try await client.index(folder: next)
            pendingFolders.removeAll { $0 == next }
            isIndexing = true
        } catch APIError.badStatus(409) {
            isIndexing = true  // a run is going; the status poll retries after it
        } catch {
            pendingFolders.removeAll { $0 == next }
            errors.engine = error.localizedDescription
        }
    }

    struct LayoutFix: Equatable {
        let typed: String
        let used: String
    }

    /// Words of the query that no document holds and no result shows, so the
    /// user knows the results match only the other words.
    var missingTerms: [String] {
        let texts = results.compactMap { $0.text?.lowercased() }
        return grounding.filter { $0.value == 0 }.keys.sorted().filter { term in
            let stem = SearchHit.stem(term.lowercased())
            return !texts.contains { $0.contains(stem) }
        }
    }

    /// The searched query with its missing words replaced by near words from the
    /// documents, at the places the engine names; nil when there is none, when a
    /// place does not hold its word, when the engine would refuse the result as
    /// too long, or while the folder cannot be searched. It is offered, never
    /// applied on its own.
    var suggestedQuery: String? {
        guard client != nil, canSearchActiveFolder, let searched = searchedQuery else { return nil }
        let missing = Set(missingTerms)
        // The engine counts Unicode scalars, not characters.
        let scalars = Array(searched.unicodeScalars)
        var places: [(range: Range<Int>, near: String)] = []
        for suggestion in suggestions where missing.contains(suggestion.word) && !suggestion.near.isEmpty {
            let length = suggestion.word.unicodeScalars.count
            for at in suggestion.at {
                guard at >= 0, at <= scalars.count - length else { return nil }
                let range = at..<(at + length)
                var typed = String.UnicodeScalarView()
                typed.append(contentsOf: scalars[range])
                guard String(typed).lowercased(with: nil).unicodeScalars.elementsEqual(suggestion.word.unicodeScalars)
                else { return nil }
                places.append((range, suggestion.near))
            }
        }
        guard !places.isEmpty else { return nil }
        var corrected = String.UnicodeScalarView()
        var end = 0
        for place in places.sorted(by: { $0.range.lowerBound < $1.range.lowerBound }) {
            guard place.range.lowerBound >= end else { return nil }
            corrected.append(contentsOf: scalars[end..<place.range.lowerBound])
            corrected.append(contentsOf: place.near.unicodeScalars)
            end = place.range.upperBound
        }
        corrected.append(contentsOf: scalars[end...])
        return corrected.count <= APIClient.maxQueryLength ? String(corrected) : nil
    }

    func search() async {
        await search(query, tryOtherLayouts: true)
    }

    /// Searches for the suggested spelling, at the user's request, if it is still
    /// the one on offer when the task starts. A new query clears the results, so
    /// it changes in one step with the start of the search. An edit or another
    /// search in between takes its place, even when the text is the same again.
    @discardableResult
    func searchSuggestion(_ suggested: String) -> Task<Void, Never> {
        let generation = searchGeneration
        return Task {
            guard !Task.isCancelled, generation == searchGeneration, let offered = suggestedQuery,
                  offered.unicodeScalars.elementsEqual(suggested.unicodeScalars) else { return }
            query = suggested
            await search(suggested, tryOtherLayouts: false)
        }
    }

    /// Searches for what the user typed, ignoring the keyboard-layout fix.
    func searchAsTyped(_ typed: String) async {
        query = typed
        await search(typed, tryOtherLayouts: false)
    }

    private func search(_ text: String, tryOtherLayouts: Bool) async {
        let q = text.trimmingCharacters(in: APIClient.querySpace)
        guard !q.isEmpty, let client, let folder = activeFolder, canSearchActiveFolder else { return }
        guard !Task.isCancelled else { return }
        clearSearchResults()
        let generation = searchGeneration
        isSearching = true
        searchStartedAt = Date()
        errors.engine = nil
        let request = Task { @MainActor in
            defer {
                if generation == self.searchGeneration {
                    self.deadlineTask?.cancel()
                    self.deadlineTask = nil
                    self.activeSearch = nil
                    self.isSearching = false
                    self.searchStartedAt = nil
                }
            }
            await self.runSearch(q, client: client, folder: folder, generation: generation,
                                 tryOtherLayouts: tryOtherLayouts)
        }
        activeSearch = request
        // Bound the entire wait, including keyboard-layout checks and any response traffic.
        deadlineTask = Task { @MainActor [weak self, waitForDeadline] in
            do { try await waitForDeadline() }
            catch { return }
            guard let self, self.searchGeneration == generation, self.isSearching else { return }
            self.stopWaiting()
            self.errors.engine = APIError.searchTimedOut.localizedDescription
        }
        await withTaskCancellationHandler {
            await request.value
        } onCancel: {
            request.cancel()
        }
    }

    private func runSearch(_ q: String, client: APIClient, folder: URL, generation: Int,
                           tryOtherLayouts: Bool) async {
        guard canContinueSearch(generation, in: folder) else { return }
        var used = q
        var fix: LayoutFix?
        if tryOtherLayouts, let other = await otherLayout(for: q, client: client, folder: folder, generation: generation) {
            used = other
            fix = LayoutFix(typed: q, used: other)
        }

        guard canContinueSearch(generation, in: folder) else { return }
        do {
            let response = try await client.search(query: used, folder: folder)
            guard canContinueSearch(generation, in: folder) else { return }
            guard response.hits.allSatisfy(authorizeSource) else {
                throw APIError.badStatus(409)
            }
            show(response, for: used, layoutFix: fix)
        } catch {
            guard canContinueSearch(generation, in: folder) else { return }
            errors.engine = error.localizedDescription
            results = []
            verdict = nil
            grounding = [:]
            confidence = nil
            translation = nil
            suggestions = []
            layoutFix = nil
            searchedQuery = nil
        }
    }

    /// Puts an engine answer on screen: the results belong to `searched`.
    func show(_ response: SearchResponse, for searched: String, layoutFix fix: LayoutFix? = nil) {
        results = response.hits
        verdict = response.verdict
        grounding = response.grounding ?? [:]
        confidence = response.confidence
        translation = response.translation
        suggestions = response.suggestions ?? []
        layoutFix = fix
        searchedQuery = searched
        if fix != nil { queryText = searched }
    }

    private func canContinueSearch(_ generation: Int, in folder: URL) -> Bool {
        !Task.isCancelled && generation == searchGeneration && activeFolder == folder && canSearchActiveFolder
    }

    /// The query re-typed in another keyboard layout, when none of the typed
    /// words is in any document and the re-typed ones are. The index decides,
    /// not a dictionary: it knows the user's own words.
    private func otherLayout(for q: String, client: APIClient, folder: URL, generation: Int) async -> String? {
        let candidates = QueryLayoutFixer.alternatives(for: q)
        guard !candidates.isEmpty, canContinueSearch(generation, in: folder) else { return nil }
        let own = try? await client.grounding(query: q, folder: folder)
        guard canContinueSearch(generation, in: folder),
              let own, QueryLayoutFixer.isUnknown(own) else { return nil }
        var best: (text: String, found: (words: Int, all: Int))?
        for candidate in candidates {
            let counted = QueryLayoutFixer.wordsToCount(in: candidate.text, typed: q)
            let counts = try? await client.grounding(query: counted, folder: folder)
            guard canContinueSearch(generation, in: folder) else { return nil }
            guard let counts else { continue }
            let found = QueryLayoutFixer.knownWords(in: counts, own: own, typed: q, script: candidate.script)
            if found.words > 0, found > (best?.found ?? (0, 0)) { best = (candidate.text, found) }
        }
        return best?.text
    }

    // MARK: - Documents

    /// Open, Preview Source and Show in Finder all require the original file.
    func checkSourceAvailability(_ hit: SearchHit) -> Bool {
        guard let folder = activeFolder, authorizeSource(hit) else { return false }
        guard FileManager.default.fileExists(atPath: hit.path) else {
            recordSourceCheck(.unavailable, for: folder)
            errors.missingSourcePath = hit.path
            return false
        }
        errors.clearMissingSource(ifMatching: hit.path)
        return true
    }

    func open(_ hit: SearchHit) {
        guard checkSourceAvailability(hit) else { return }
        NSWorkspace.shared.open(hit.fileURL)
    }

    func showInFinder(_ hit: SearchHit) {
        guard checkSourceAvailability(hit) else { return }
        NSWorkspace.shared.activateFileViewerSelecting([hit.fileURL])
    }

    func copyPath(_ hit: SearchHit) {
        guard authorizeSource(hit) else { return }
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(hit.path, forType: .string)
    }

    func checkStatus() async {
        guard let client, !isSubmittingIndex, !Task.isCancelled else { return }
        statusGeneration += 1
        let generation = statusGeneration
        do {
            let s = try await client.status()
            guard generation == statusGeneration, !Task.isCancelled else { return }
            serverOnline = true
            docCount = s.docCount
            // Discard readiness before publishing an idle status after a scan.
            // The completed result may describe a new scope or a failed scan.
            if isIndexing || s.indexing {
                invalidateReadiness()
            }
            if s.indexing && !isIndexing {
                clearSearchResults()
                lastSourceCheck = nil
            }
            isIndexing = s.indexing
            if s.error != reportedIndexError {
                reportedIndexError = s.error
                if let failure = s.error {
                    errors.engine = String(localized: "A folder could not be indexed: \(failure)")
                }
            }
        } catch {
            guard generation == statusGeneration, !Task.isCancelled else { return }
            serverOnline = false
            invalidateReadiness()
            invalidateSearch()
            return
        }
        await refreshReadiness()
        guard generation == statusGeneration, !Task.isCancelled else { return }
        await indexNextPending()
    }

    private func invalidateReadiness() {
        readinessGeneration += 1
        readiness = nil
    }

    private func refreshReadiness() async {
        guard !isSubmittingIndex, !isIndexing, let folder = activeFolder, !pendingFolders.contains(folder),
              let client else { return }
        readinessGeneration += 1
        let generation = readinessGeneration
        let snapshot = try? await client.libraryReadiness(folder: folder)
        guard generation == readinessGeneration, activeFolder == folder, !isSubmittingIndex, !isIndexing,
              !pendingFolders.contains(folder), !Task.isCancelled else { return }
        readiness = snapshot
    }

    func startPollingStatus() {
        statusTask?.cancel()
        statusTask = Task {
            while !Task.isCancelled {
                await checkStatus()
                let busy = isIndexing || !pendingFolders.isEmpty
                try? await Task.sleep(for: .seconds(busy ? 2 : 10))
            }
        }
    }

    func stopPollingStatus() {
        statusTask?.cancel()
        statusTask = nil
    }
}
