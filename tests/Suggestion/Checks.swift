import Foundation

private enum FixtureFailure: Error { case failed(String) }

private func check(_ condition: Bool, _ message: String) throws {
    if !condition { throw FixtureFailure.failed(message) }
}

/// Stands in for the engine: every search answers with the current fixture.
/// No task is sent to URLSession and no network listener is created.
private actor FakeSession: URLSessionProtocol {
    private let folder: String
    private var answer = ""
    private var online = true
    private(set) var searched: [String] = []
    private(set) var groundingAsked = 0

    init(folder: String) { self.folder = folder }

    func answerNext(_ json: String) { answer = json }
    func setOnline(_ value: Bool) { online = value }

    func data(for request: URLRequest) async throws -> (Data, URLResponse) {
        let url = request.url!
        // As the engine reads them: a "+" that is not escaped is a space.
        var components = URLComponents(url: url, resolvingAgainstBaseURL: false)!
        components.percentEncodedQuery = components.percentEncodedQuery?.replacingOccurrences(of: "+", with: "%20")
        let items = components.queryItems
        func sent(_ name: String) -> String { items?.first { $0.name == name }?.value ?? "" }
        let data: Data
        switch url.path {
        case "/api/status":
            guard online else { throw URLError(.cannotConnectToHost) }
            data = Data(#"{"indexing":false,"doc_count":1}"#.utf8)
        case "/api/library-readiness":
            guard sent("folder") == folder else { throw FixtureFailure.failed("another folder was asked for") }
            data = try JSONSerialization.data(withJSONObject:
                ["folder": folder, "ready": 1, "skipped": [String]()] as [String: Any])
        case "/api/search":
            guard sent("folder") == folder else { throw FixtureFailure.failed("another folder was searched") }
            searched.append(sent("q"))
            data = Data(answer.utf8)
        case "/api/grounding":
            guard sent("folder") == folder else { throw FixtureFailure.failed("another folder was counted") }
            groundingAsked += 1
            data = Data(#"{"grounding":{"word":1}}"#.utf8)
        default:
            throw FixtureFailure.failed("unexpected request path")
        }
        return (data, HTTPURLResponse(url: url, statusCode: 200, httpVersion: "HTTP/1.1", headerFields: nil)!)
    }
}

@main
private struct SuggestionChecks {
    @MainActor
    static func main() async throws {
        let suite = "andantino-suggestion-" + UUID().uuidString
        let defaults = UserDefaults(suiteName: suite)!
        defer { defaults.removePersistentDomain(forName: suite) }
        let support = FileManager.default.temporaryDirectory.appending(path: suite, directoryHint: .isDirectory)
        defer { try? FileManager.default.removeItem(at: support) }
        let library = support.appending(path: "c++ notes", directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: library, withIntermediateDirectories: true)
        let folder = SearchViewModel.canonicalFolder(library).path(percentEncoded: false)
        defaults.set([folder], forKey: "folders")
        defaults.set(folder, forKey: "activeFolder")
        let session = FakeSession(folder: folder)
        let model = SearchViewModel(engine: Engine(appSupport: support), defaults: defaults,
                                    client: APIClient(port: 1, credential: EngineCredential(), session: session))
        await model.checkStatus()
        try check(model.canSearchActiveFolder, "synthetic folder is not searchable")

        /// One offer in the engine's form.
        func offer(_ word: String, _ near: String, _ at: Int...) -> String {
            #"{"word":"\#(word)","near":"\#(near)","at":[\#(at.map(String.init).joined(separator: ","))]}"#
        }

        func search(_ query: String, grounding: String, suggestions: String?, text: String = "Lease") async {
            let extra = suggestions.map { ",\"suggestions\":\($0)" } ?? ""
            await session.answerNext("""
                {"hits":[{"path":"\(folder)lease.txt","score":1,"text":"\(text)"}],"grounding":\(grounding)\(extra)}
                """)
            model.query = ""
            model.query = query
            await model.search()
        }

        /// Scalar by scalar: `==` takes composed and decomposed letters for equal.
        func offers(_ expected: String?) -> Bool {
            model.suggestedQuery.map { Array($0.unicodeScalars) } == expected.map { Array($0.unicodeScalars) }
        }

        let agreement = "[\(offer("agrement", "agreement", 0))]"
        await search("Agrement", grounding: #"{"agrement":0}"#, suggestions: agreement)
        try check(offers("agreement"), "the near word was not offered")
        try check(model.query == "Agrement" && model.searchedQuery == "Agrement" && model.results.count == 1,
                  "the query or the results changed without the user asking")
        let before = await session.searched
        try check(before == ["Agrement"], "a suggestion ran a search on its own")

        await session.answerNext(#"{"hits":[],"grounding":{"agreement":1}}"#)
        let askedBefore = await session.groundingAsked
        await model.searchSuggestion(model.suggestedQuery!).value
        let askedAfter = await session.groundingAsked
        try check(askedAfter == askedBefore, "an accepted suggestion was tried in other keyboard layouts")
        let after = await session.searched
        try check(after == ["Agrement", "agreement"] && model.query == "agreement"
                  && model.searchedQuery == "agreement", "accepting did not search for the near word")
        try check(model.suggestedQuery == nil, "the suggestion outlived its search")

        // An edit made after the click stays.
        await search("agrement", grounding: #"{"agrement":0}"#, suggestions: agreement)
        var sentBefore = await session.searched
        var accepted = model.searchSuggestion("agreement")
        model.query = "new input"
        await accepted.value
        var sentAfter = await session.searched
        try check(model.query == "new input" && model.searchedQuery == nil && sentAfter == sentBefore,
                  "an accepted suggestion overwrote a later edit")

        // So does an edit made before it, when the button on screen is a moment old.
        await search("agrement", grounding: #"{"agrement":0}"#, suggestions: agreement)
        sentBefore = await session.searched
        model.query = "new input"
        await model.searchSuggestion("agreement").value
        sentAfter = await session.searched
        try check(model.query == "new input" && sentAfter == sentBefore, "an old button overwrote an earlier edit")

        // An edit that `==` does not see: the decomposed letter becomes the composed one.
        let decomposed = "agrement cafe\u{0301}", composed = "agrement caf\u{00E9}"
        await search(decomposed, grounding: #"{"agrement":0}"#, suggestions: agreement)
        try check(offers("agreement cafe\u{0301}"), "the decomposed letter did not stay in the offer")
        sentBefore = await session.searched
        accepted = model.searchSuggestion("agreement cafe\u{0301}")
        model.query = composed
        await accepted.value
        sentAfter = await session.searched
        try check(Array(model.query.unicodeScalars) == Array(composed.unicodeScalars) && sentAfter == sentBefore,
                  "an accepted suggestion overwrote a later edit of one letter")
        // And an old button does not take the offer for the text as it is now.
        await search(composed, grounding: #"{"agrement":0}"#, suggestions: agreement)
        sentBefore = await session.searched
        await model.searchSuggestion("agreement cafe\u{0301}").value
        sentAfter = await session.searched
        try check(Array(model.query.unicodeScalars) == Array(composed.unicodeScalars) && sentAfter == sentBefore,
                  "an old button searched for a text that is not on offer")

        // Edited away and back to the same text before the search starts: it is the user's to start.
        await search("agrement", grounding: #"{"agrement":0}"#, suggestions: agreement)
        sentBefore = await session.searched
        accepted = model.searchSuggestion("agreement")
        model.query = "agreemen"
        model.query = "agreement"
        await accepted.value
        sentAfter = await session.searched
        try check(sentAfter == sentBefore, "a replaced suggestion still searched")
        await search("agrement", grounding: #"{"agrement":0}"#, suggestions: agreement)
        sentBefore = await session.searched
        accepted = model.searchSuggestion("agreement")
        await model.search()
        await accepted.value
        sentAfter = await session.searched
        try check(sentAfter == sentBefore + ["agrement"], "the later of two searches must be the only one")
        // The same offer again after a later edit needs a click of its own.
        sentBefore = sentAfter
        accepted = model.searchSuggestion("agreement")
        model.query = "new input"
        model.query = "agrement"
        model.show(try JSONDecoder().decode(SearchResponse.self, from: Data(
            #"{"hits":[],"grounding":{"agrement":0},"suggestions":\#(agreement)}"#.utf8)), for: "agrement")
        try check(offers("agreement"), "the same offer is not back")
        await accepted.value
        sentAfter = await session.searched
        try check(model.query == "agrement" && sentAfter == sentBefore, "an old click took the later offer")
        // Two clicks are one search.
        sentBefore = sentAfter
        accepted = model.searchSuggestion("agreement")
        let second = model.searchSuggestion("agreement")
        await accepted.value
        await second.value
        sentAfter = await session.searched
        try check(sentAfter == sentBefore + ["agreement"], "one search, not \(sentAfter.count - sentBefore.count)")

        // A click that is cancelled before its search starts changes nothing.
        await search("agrement", grounding: #"{"agrement":0}"#, suggestions: agreement)
        sentBefore = await session.searched
        accepted = model.searchSuggestion("agreement")
        accepted.cancel()
        await accepted.value
        sentAfter = await session.searched
        try check(model.query == "agrement" && offers("agreement") && sentAfter == sentBefore,
                  "a cancelled click changed the query or the results")

        // While the engine does not answer there is no offer, and a late click keeps the results.
        await search("agrement", grounding: #"{"agrement":0}"#, suggestions: agreement)
        sentBefore = await session.searched
        await session.setOnline(false)
        await model.checkStatus()
        try check(model.results.count == 1 && model.suggestedQuery == nil, "offered while nothing can be searched")
        await model.searchSuggestion("agreement").value
        sentAfter = await session.searched
        try check(model.query == "agrement" && model.results.count == 1 && sentAfter == sentBefore,
                  "a click without the engine lost the query or the results")
        await session.setOnline(true)
        await model.checkStatus()
        try check(offers("agreement"), "the offer did not come back with the engine")
        // The same when the engine stops answering between the click and the search.
        accepted = model.searchSuggestion("agreement")
        model.serverOnline = false
        await accepted.value
        sentAfter = await session.searched
        try check(model.query == "agrement" && model.results.count == 1 && sentAfter == sentBefore,
                  "an engine that stopped after the click cost the query or the results")
        await model.checkStatus()

        // With no results at all the word is still offered, for the "Nothing found" view.
        await session.answerNext(#"{"hits":[],"grounding":{"agrement":0},"suggestions":\#(agreement)}"#)
        model.query = "agrement"
        await model.search()
        try check(model.results.isEmpty && model.searchedQuery == "agrement" && offers("agreement"),
                  "an answer without results lost the suggestion")

        // Only the named places change. They count Unicode scalars: the emoji is one, the
        // decomposed "é" and "й" are two, and the letters around them stay as typed.
        for (query, at, expected) in [
            ("agrement, Agrement!", [0, 10], "agreement, agreement!"),
            ("agrement\u{180B} agrement", [10], "agrement\u{180B} agreement"),
            ("agrement\u{200B}face agrement", [14], "agrement\u{200B}face agreement"),
            ("\u{1F44D} cafe\u{301} agrement раи\u{306}он", [8], "\u{1F44D} cafe\u{301} agreement раи\u{306}он"),
        ] {
            let places = at.map(String.init).joined(separator: ",")
            await search(query, grounding: #"{"agrement":0}"#,
                         suggestions: #"[{"word":"agrement","near":"agreement","at":[\#(places)]}]"#)
            try check(offers(expected), "wrong places changed: \(query)")
        }

        // White space at the ends, U+200B with it, is cut before the search, so the places
        // are those in the query as sent.
        for query in ["agrement\u{200B}", "\u{200B}agrement", " agrement\n"] {
            await search(query, grounding: #"{"agrement":0}"#, suggestions: agreement)
            let sent = await session.searched.last
            try check(sent == "agrement" && offers("agreement"), "not offered for the query without its ends")
        }
        // At another place an invisible character is part of the query and stays.
        await search("rent\u{200B} agrement", grounding: #"{"agrement":0}"#,
                     suggestions: "[\(offer("agrement", "agreement", 6))]")
        try check(offers("rent\u{200B} agreement"), "an invisible character inside the query was lost")

        // Several words, in any order of the offers.
        await search("квартры договр", grounding: #"{"квартры":0,"договр":0}"#,
                     suggestions: "[\(offer("договр", "договор", 8)),\(offer("квартры", "квартиры", 0))]")
        try check(offers("квартиры договор"), "both missing words were not corrected")
        await search("שכרות", grounding: #"{"שכרות":0}"#, suggestions: "[\(offer("שכרות", "שכירות", 0))]")
        try check(offers("שכירות"), "the Hebrew near word was not offered")
        // Wide letters are Hebrew too: the word is compared whole, so the near word in the
        // result does not count as the typed one.
        let wide = (typed: "\u{FB24}\u{FB25}\u{FB24}\u{FB25}\u{FB24}\u{FB23}", held: "\u{FB24}\u{FB25}\u{FB24}\u{FB25}\u{FB23}")
        await search(wide.typed, grounding: "{\"\(wide.typed)\":0}",
                     suggestions: "[\(offer(wide.typed, wide.held, 0))]", text: wide.held)
        try check(offers(wide.held), "the near word in wide Hebrew letters was not offered")
        // One wide letter does not make an English word a Hebrew one, a usual letter does.
        let letters = "\u{FB24}\u{FB25}\u{FB24}\u{FB25}"
        for (term, text, shown) in [("\(letters)ai", "Draft: ה\(letters)zz. Signed: \(letters)ai.", "\(letters)ai"),
                                    (letters, "Draft: ה\(letters). Signed: \(letters).", letters),
                                    ("\u{FB22}category", "Entries: \u{FB22}categories.", "\u{FB22}categories"),
                                    ("category\u{FB22}", "Entries: categories.", "categories"),
                                    ("הmeeting", "two הmeetings", "הmeetings"),
                                    ("הcontract", "Notes on הcontraption. Signed הcontract.", "הcontract"),
                                    ("\u{FB24}\u{FB25}2025", "see \u{FB24}\u{FB25}2026, \u{FB24}\u{FB25}2025", "\u{FB24}\u{FB25}2025"),
                                    ("דוח2025", "see דוח2025", "דוח2025")] {
            try check(SearchHit.wordRanges(of: term, in: text).map { String(text[$0]) } == [shown],
                      "\(term) was not found in \(text)")
        }
        try check(SearchHit.stem("categoryד") == "categoryד", "a word with a Hebrew ending was cut")
        await search("הcontrat", grounding: #"{"הcontrat":0}"#,
                     suggestions: "[\(offer("הcontrat", "הcontract", 0))]", text: "Signed הcontract.")
        try check(offers("הcontract"), "the near word of a word that begins with a Hebrew letter was not offered")
        model.query = "שכ"
        try check(model.suggestedQuery == nil && model.suggestions.isEmpty,
                  "editing the query must withdraw the suggestion")

        // A place that does not hold the word means no offer at all.
        for places in [[1], [-1], [9], [Int.max], [0, 0], [0, 1], [0, 99]] {
            let at = places.map(String.init).joined(separator: ",")
            await search("agrement rent", grounding: #"{"agrement":0}"#,
                         suggestions: #"[{"word":"agrement","near":"agreement","at":[\#(at)]}]"#)
            try check(model.results.count == 1 && model.suggestedQuery == nil, "offered for the places \(places)")
        }

        // Nor does one with the same letters in other scalars, which `==` takes for equal.
        await search("a\u{323}\u{307}bcd", grounding: "{\"a\u{307}\u{323}bcd\":0}",
                     suggestions: "[\(offer("a\u{307}\u{323}bcd", "abcd", 0))]")
        try check(model.missingTerms.count == 1 && model.suggestedQuery == nil, "offered for other scalars")

        await search("квартир", grounding: #"{"квартир":0}"#,
                     suggestions: "[\(offer("квартир", "квартира", 0))]", text: "Договор аренды квартиры")
        try check(model.missingTerms.isEmpty && model.suggestedQuery == nil,
                  "a word the results show is not missing and needs no suggestion")

        for (extra, what) in [(nil, "no suggestions"), (#"{"agrement":"agreement"}"#, "malformed suggestions"),
                              ("[]", "an empty list"),
                              ("[\(offer("agrement", "", 0))]", "an empty near word")] as [(String?, String)] {
            await search("agrement", grounding: #"{"agrement":0}"#, suggestions: extra)
            try check(model.results.count == 1 && model.suggestedQuery == nil,
                      "an answer with \(what) must be shown without an offer")
        }

        // The server refuses a longer query, so it must not be offered. It counts
        // Unicode scalars: "q" with its accent is one character and two of them.
        // The correction adds one letter, so these come to 500 and 501.
        let filler = String(repeating: "rent ", count: 97) + "q\u{301}rrr"
        for (query, offered) in [("agrement " + filler, true), ("agrement " + filler + "r", false)] {
            await search(query, grounding: #"{"agrement":0}"#, suggestions: agreement)
            try check((model.suggestedQuery != nil) == offered,
                      "a query of \(query.unicodeScalars.count) scalars plus one: offered must be \(offered)")
        }

        // A "+" gets there as it is. As a space, one at the start would not count.
        for (query, offered) in [("+agrement " + String(filler.dropLast()), true), ("+agrement " + filler, false)] {
            await search(query, grounding: #"{"agrement":0}"#, suggestions: "[\(offer("agrement", "agreement", 1))]")
            let reached = await session.searched.last
            try check(reached == query && (model.suggestedQuery != nil) == offered,
                      "a query of \(query.unicodeScalars.count) scalars with a plus: offered must be \(offered)")
        }

        // The engine cuts the separators U+001C to U+001F from the ends too, so they do not count.
        await search("\u{1C}agrement " + filler + "\u{1F}", grounding: #"{"agrement":0}"#, suggestions: agreement)
        try check(offers("agreement " + filler), "white space that the engine cuts counted against the limit")

        // Last, because the engine does not come back: a restart that fails leaves the results
        // on screen, and the status before it still says that the folder can be searched.
        await search("agrement", grounding: #"{"agrement":0}"#, suggestions: agreement)
        sentBefore = await session.searched
        setenv("ANDANTINO_PYTHON", support.appending(path: "missing").path(percentEncoded: false), 1)
        setenv("ANDANTINO_ENGINE", support.path(percentEncoded: false), 1)
        await model.startEngine()
        guard case .failed = model.engineState else { throw FixtureFailure.failed("a missing engine started") }
        try check(model.canSearchActiveFolder && model.suggestedQuery == nil, "offered without an engine")
        await model.searchSuggestion("agreement").value
        sentAfter = await session.searched
        try check(model.query == "agrement" && model.results.count == 1 && sentAfter == sentBefore,
                  "a click after a failed restart lost the query or the results")

        print("PASS near-word suggestion: offered, never applied, searched on request")
    }
}
