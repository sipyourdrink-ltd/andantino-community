import QuickLook
import SwiftUI
import UniformTypeIdentifiers

struct SearchView: View {
    @Bindable var vm: SearchViewModel
    @State private var showFolderPicker = false
    @State private var selection: SearchHit.ID?
    @State private var previewURL: URL?
    @State private var sourceSelection: SourceSelection?
    @State private var showReadiness = false
    @State private var chooseAfterReadiness = false
    @State private var searchIsSlow = false
    @FocusState private var focus: Focus?

    private enum Focus { case field, results }

    private var canSearch: Bool {
        vm.canSearchActiveFolder
    }

    var body: some View {
        VStack(spacing: 0) {
            searchField
                .padding(.horizontal, 16)
                .padding(.vertical, 12)

            Divider()

            content
                .frame(maxWidth: .infinity, maxHeight: .infinity)

            if let error = vm.error {
                errorBar(error)
            }

            statusBar
        }
        .tint(Theme.accent)
        .fileImporter(isPresented: $showFolderPicker, allowedContentTypes: [.folder],
                      allowsMultipleSelection: true) { result in
            if case .success(let urls) = result {
                Task { await vm.addFolders(urls) }
            }
        }
        .dropDestination(for: URL.self) { urls, _ in
            let folders = SearchViewModel.folders(among: urls)
            guard !folders.isEmpty else { return false }
            Task { await vm.addFolders(folders) }
            return true
        }
        .quickLookPreview($previewURL, in: vm.results.map(\.fileURL))
        .sheet(item: $sourceSelection) { source in
            SourcePDFView(source: source, didCheck: vm.recordSourceCheck)
        }
        .sheet(isPresented: $showReadiness, onDismiss: {
            if chooseAfterReadiness {
                chooseAfterReadiness = false
                showFolderPicker = true
            }
        }) {
            LibraryReadinessView(
                folder: vm.activeFolder, snapshot: vm.readiness, sourceCheck: vm.lastSourceCheck,
                indexing: vm.isIndexing, online: vm.serverOnline,
                chooseFolder: { chooseAfterReadiness = true; showReadiness = false },
                rescan: { Task { await vm.rescanActiveFolder() } },
                returnToSearch: { showReadiness = false; focus = .field }
            )
        }
        .onChange(of: vm.activeFolder) { _, _ in
            sourceSelection = nil
            previewURL = nil
        }
        .onAppear { if canSearch { focus = .field } }
        .onChange(of: canSearch) { _, ready in
            if ready && focus == nil { focus = .field }
        }
        .onChange(of: vm.results.map(\.id)) { _, ids in
            selection = ids.first
        }
        .task(id: vm.searchStartedAt) {
            searchIsSlow = false
            guard vm.isSearching else { return }
            try? await Task.sleep(for: .seconds(6))
            searchIsSlow = !Task.isCancelled && vm.isSearching
        }
    }

    // MARK: - Search field

    private var searchField: some View {
        HStack(spacing: 8) {
            Image(systemName: "magnifyingglass")
                .foregroundStyle(.secondary)
                .accessibilityHidden(true)
            TextField("Search your documents", text: $vm.query)
                .textFieldStyle(.plain)
                .font(.title3)
                .focused($focus, equals: .field)
                .disabled(!canSearch)
                .onSubmit {
                    guard canSearch, !vm.isSearching else { return }
                    Task { await vm.search() }
                }
                .onKeyPress(.downArrow) {
                    guard let first = vm.results.first else { return .ignored }
                    selection = selection ?? first.id
                    focus = .results
                    return .handled
                }
            if vm.isSearching {
                ProgressView()
                    .controlSize(.small)
            } else if !vm.query.isEmpty {
                Button {
                    vm.query = ""
                    focus = .field
                } label: {
                    Image(systemName: "xmark.circle.fill")
                }
                .buttonStyle(.plain)
                .foregroundStyle(.secondary)
                .help("Clear")
                .accessibilityLabel("Clear search")
            }
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 8)
        .background(.background, in: RoundedRectangle(cornerRadius: 8))
        .overlay {
            RoundedRectangle(cornerRadius: 8)
                .strokeBorder(focus == .field ? Theme.accent : Color.secondary.opacity(0.4),
                              lineWidth: focus == .field ? 2 : 1)
        }
    }

    // MARK: - Content by state

    @ViewBuilder
    private var content: some View {
        if case .failed(let message) = vm.engineState, vm.results.isEmpty {
            ContentUnavailableView {
                Label("Search is not running", systemImage: "exclamationmark.triangle")
                    .symbolRenderingMode(.monochrome)
            } description: {
                Text(message)
            } actions: {
                Button("Try Again") { Task { await vm.startEngine() } }
            }
        } else if vm.activeFolder == nil {
            ContentUnavailableView {
                BrandHeading(artwork: .owl, title: Text("Add the folder with your documents"))
            } description: {
                Text("Choose a folder. Andantino automatically recognizes text in scanned PDFs on this Mac.")
            } actions: {
                Button("Add Folder…") { showFolderPicker = true }
                    .buttonStyle(.borderedProminent)
                    .keyboardShortcut(.defaultAction)
            }
        } else if vm.isIndexing && vm.results.isEmpty {
            ContentUnavailableView {
                Label("Indexing documents…", systemImage: "doc.text.magnifyingglass")
            } description: {
                Text("Andantino is preparing the selected folder for local search.")
            } actions: {
                ProgressView()
                    .accessibilityHidden(true)
            }
        } else if !vm.isIndexing && vm.activeScopeTooLarge {
            ContentUnavailableView {
                Label("This folder is not ready to search", systemImage: "folder")
            } description: {
                Text("The index is not ready for a folder this large. Choose a smaller subfolder.")
            } actions: {
                Button("Choose Folder") { showFolderPicker = true }
                    .buttonStyle(.borderedProminent)
            }
        } else if vm.searchedQuery == nil {
            if vm.isSearching {
                searching
            } else if vm.canSearchActiveFolder {
                ready
            } else {
                let needsRescan = vm.activeFolderNeedsRescan
                ContentUnavailableView {
                    Label("This folder is not ready to search", systemImage: "doc.text.magnifyingglass")
                } description: {
                    if needsRescan {
                        Text("Search uses the latest completed scan. Rescan this folder to search it.")
                    } else {
                        Text("Check what was indexed before searching this folder.")
                    }
                } actions: {
                    if needsRescan {
                        Button("Rescan Folder") { Task { await vm.rescanActiveFolder() } }
                            .buttonStyle(.borderedProminent)
                    } else {
                        Button("Can I search?") { showReadiness = true }
                    }
                }
            }
        } else if vm.results.isEmpty, !vm.isSearching, let searched = vm.searchedQuery {
            ContentUnavailableView {
                Label("Nothing found for «\(searched)»", systemImage: "magnifyingglass")
                    .lineLimit(vm.suggestedQuery == nil ? nil : 3)
            } description: {
                VStack(spacing: 8) {
                    if let folder = vm.activeFolder {
                        Text("No match in the last completed scan of \(folder.lastPathComponent). Try a name, date, or phrase from that folder.")
                    }
                    // Not among the actions, where a long title does not wrap. The view does not
                    // scroll, so a very long query is shortened here and in the title.
                    if let suggested = vm.suggestedQuery {
                        Button { vm.searchSuggestion(suggested) } label: {
                            Text("Search for «\(suggested)»").lineLimit(3).truncationMode(.middle)
                        }
                        .buttonStyle(.link)
                    }
                }
            } actions: {
                Button("Edit Search") { focus = .field }
                    .buttonStyle(.bordered)
            }
        } else {
            results
                .disabled(vm.isSearching)
                .opacity(vm.isSearching ? 0.45 : 1)
                .overlay {
                    if vm.isSearching { searching }
                }
        }
    }

    private var ready: some View {
        ContentUnavailableView {
            BrandHeading(artwork: .mark, title: Text("Search the selected folder"))
        } description: {
            Text("Try a name, an amount, or a phrase you remember.")
        }
    }

    private var searching: some View {
        VStack(spacing: 8) {
            ProgressView()
            Text("Searching…")
                .font(.callout)
                .foregroundStyle(.secondary)
            if let started = vm.searchStartedAt {
                Text(started, style: .timer)
                    .monospacedDigit()
                    .accessibilityLabel("Elapsed search time")
            }
            Button("Stop Waiting") {
                vm.stopWaiting()
                focus = .field
            }
            .keyboardShortcut(.cancelAction)
            if searchIsSlow {
                Text("The first search after launch takes longer while the search model loads.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .multilineTextAlignment(.center)
                    .frame(maxWidth: 320)
            }
        }
        .padding(20)
        .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 10))
    }

    // MARK: - Results

    private var results: some View {
        let lessLikely = vm.confidence == MatchConfidence.none ? [] : vm.results.filter { $0.match == MatchConfidence.none }
        let likely = vm.results.filter { hit in !lessLikely.contains { $0.id == hit.id } }
        let queryLanguage = vm.searchedQuery.flatMap(QueryLayoutFixer.dominantScript(of:)).map(\.languageCode)
        return List(selection: $selection) {
            ForEach(Array(notices.enumerated()), id: \.offset) { _, notice in
                notice
                    .listRowSeparator(.hidden)
                    .selectionDisabled()
            }
            ForEach(likely) { hit in
                ResultRow(hit: hit, grounding: vm.grounding, translation: vm.translation,
                          queryLanguage: queryLanguage, isBestMatch: hit.id == likely.first?.id && isStrong(hit),
                          onPreview: { previewSource(hit) })
                    .tag(hit.id)
            }
            if !lessLikely.isEmpty {
                Section("Less likely") {
                    ForEach(lessLikely) { hit in
                        ResultRow(hit: hit, grounding: vm.grounding, translation: vm.translation,
                                  queryLanguage: queryLanguage, onPreview: { previewSource(hit) })
                            .tag(hit.id)
                    }
                }
            }
        }
        .listStyle(.inset)
        .focused($focus, equals: .results)
        .contextMenu(forSelectionType: SearchHit.ID.self) { ids in
            if let hit = hit(ids) {
                Button("Open") { vm.open(hit) }
                Button("Preview Source") { previewSource(hit) }
                Button("Show in Finder") { vm.showInFinder(hit) }
                Divider()
                Button("Copy Path") { vm.copyPath(hit) }
            }
        } primaryAction: { ids in
            if let hit = hit(ids) { previewSource(hit) }
        }
        .onKeyPress(.space) {
            guard let hit = hit(selection.map { [$0] } ?? []) else { return .ignored }
            if previewURL == nil { previewSource(hit) }
            else { previewURL = nil }
            return .handled
        }
        .onKeyPress(.escape) {
            focus = .field
            return .handled
        }
    }

    private func previewSource(_ hit: SearchHit) {
        guard let folder = vm.activeFolder, vm.checkSourceAvailability(hit) else { return }
        let url = hit.fileURL.standardizedFileURL.resolvingSymlinksInPath()
        if url.pathExtension.lowercased() == "pdf" {
            let quote = hit.ocrPage == nil
                ? hit.matchedLine(grounding: vm.grounding, translation: vm.translation)?.text : nil
            sourceSelection = SourceSelection(url: url, quote: quote, folder: folder, ocrPage: hit.ocrPage)
        } else {
            previewURL = hit.fileURL
        }
    }

    private func hit(_ ids: Set<SearchHit.ID>) -> SearchHit? {
        vm.results.first { ids.contains($0.id) }
    }

    private func isStrong(_ hit: SearchHit) -> Bool {
        hit.match == .strong || (hit.match == nil && vm.confidence == .strong)
    }

    /// What the results are and are not, most important first.
    private var notices: [SearchNotice] {
        var out: [SearchNotice] = []
        if let fix = vm.layoutFix {
            out.append(SearchNotice(
                systemImage: "keyboard",
                text: Text("Showing results for «\(fix.used)»: «\(fix.typed)» looks typed in another keyboard layout."),
                actionTitle: "Search for «\(fix.typed)»",
                action: { Task { await vm.searchAsTyped(fix.typed) } }))
        }
        let missing = vm.missingTerms
        // A near word from the documents is one click away on the same line.
        let suggested = vm.suggestedQuery
        let suggestionTitle: LocalizedStringKey? = suggested.map { "Search for «\($0)»" }
        let searchSuggested: (() -> Void)? = suggested.map { text in
            { vm.searchSuggestion(text) }
        }
        let missingList = missing.map { "«\($0)»" }.formatted(.list(type: .and))
        // A word no document holds and the translation that found the results
        // are one story, so they share one line.
        var translationShown = false
        if let translation = vm.translation, vm.results.contains(where: { $0.lang == translation.lang }),
           let also = Self.alsoSearched(translation) {
            let text = missing.isEmpty ? also : Text("No document contains \(missingList).") + Text(verbatim: " ") + also
            out.append(SearchNotice(systemImage: "globe", text: text,
                                    actionTitle: suggestionTitle, action: searchSuggested))
            translationShown = true
        }
        switch vm.confidence {
        case .none?:
            out.append(SearchNotice(systemImage: "questionmark.circle",
                                    text: Text("No document clearly answers this. These are the closest.")))
        case .weak?:
            out.append(SearchNotice(systemImage: "questionmark.circle",
                                    text: Text("These documents are close in meaning, but none clearly answers this.")))
        case .strong?, nil:
            if vm.confidence == nil, let verdict = vm.verdict, !verdict.isEmpty {
                out.append(SearchNotice(systemImage: "info.circle", text: Text(verdict)))
            }
        }
        if !missing.isEmpty, !translationShown {
            out.append(SearchNotice(systemImage: "text.badge.xmark",
                                    text: Text("No document contains \(missingList). The results match by meaning or by your other words."),
                                    actionTitle: suggestionTitle, action: searchSuggested))
        }
        return out
    }

    /// Why documents in another language are listed, and which words are
    /// marked in them.
    private static func alsoSearched(_ translation: QueryTranslation) -> Text? {
        switch translation.lang {
        case "en": Text("Also searched in English: «\(translation.text)».")
        case "ru": Text("Also searched in Russian: «\(translation.text)».")
        case "he": Text("Also searched in Hebrew: «\(translation.text)».")
        default: nil
        }
    }

    // MARK: - Bars

    private func errorBar(_ message: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Image(systemName: "exclamationmark.triangle.fill")
                .symbolRenderingMode(.monochrome)
                .foregroundStyle(.primary)
                .accessibilityHidden(true)
            Text(message)
                .font(.callout)
                .fixedSize(horizontal: false, vertical: true)
                .textSelection(.enabled)
            Spacer(minLength: 0)
            Button("Dismiss") { vm.dismissError() }
                .buttonStyle(.link)
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 8)
        .background(Theme.accent.opacity(0.10))
    }

    private var statusBar: some View {
        HStack(spacing: 6) {
            Group {
                if vm.serverOnline {
                    Text("On this Mac")
                } else if case .failed = vm.engineState {
                    // The whole message is in the middle of the window already.
                    Text("Search is not running")
                } else {
                    Text(vm.engineState.label)
                }
            }
            .lineLimit(1)
            if vm.serverOnline {
                Text(verbatim: "·").accessibilityHidden(true)
                if let folder = vm.activeFolder {
                    Text(folder.lastPathComponent).lineLimit(1).truncationMode(.middle)
                }
                if !vm.activeScopeTooLarge, let ready = vm.readiness?.ready {
                    Text("\(ready) docs").monospacedDigit()
                }
                if vm.isIndexing {
                    ProgressView()
                        .controlSize(.mini)
                    Text("Indexing…")
                }
            }
            Spacer()
            if vm.folders.count > 1 {
                Menu("Search Folder") {
                    ForEach(vm.folders, id: \.self) { folder in
                        Button(folder.lastPathComponent) { Task { await vm.selectFolder(folder) } }
                    }
                }
            }
            Button("Can I search?") { showReadiness = true }
                .buttonStyle(.link)
            SettingsLink {
                Text("Folders…")
            }
            .buttonStyle(.link)
        }
        .font(.caption)
        .foregroundStyle(.secondary)
        .padding(.horizontal, 16)
        .padding(.vertical, 5)
        .background(.bar)
    }
}

extension LayoutScript {
    /// The engine's language code for documents written in this script.
    var languageCode: String {
        switch self {
        case .latin: "en"
        case .cyrillic: "ru"
        case .hebrew: "he"
        }
    }
}
