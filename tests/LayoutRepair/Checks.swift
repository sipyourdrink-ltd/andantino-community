import Foundation

private enum FixtureFailure: Error { case failed(String) }

/// Stands in for the engine. `/api/grounding` counts the words of three or more
/// characters that a fixed vocabulary holds; one with `_` is found when any of its
/// parts is, a short one too, and in `words` only when a part with a letter is. Stop
/// words are not counted; it has two of them. The engine's own counts of names with
/// numbers are tested in test_library_index.py.
/// No task is sent to URLSession and no network listener is created.
private actor FakeSession: URLSessionProtocol {
    private let folder: String
    private let vocabulary: Set<String>
    private let sendsWords: Bool

    init(folder: String, vocabulary: Set<String>, sendsWords: Bool) {
        self.folder = folder
        self.vocabulary = vocabulary
        self.sendsWords = sendsWords
    }

    func data(for request: URLRequest) async throws -> (Data, URLResponse) {
        let url = request.url!
        let body: Any
        switch url.path {
        case "/api/status":
            body = ["indexing": false, "doc_count": 1]
        case "/api/library-readiness":
            body = ["folder": folder, "ready": 1, "skipped": [String]()] as [String: Any]
        case "/api/search":
            body = ["hits": [String]()]
        case "/api/grounding":
            let query = URLComponents(url: url, resolvingAgainstBaseURL: false)!
                .queryItems!.first { $0.name == "q" }!.value!
            var counts: [String: Int] = [:], words: [String: Int] = [:]
            for word in query.lowercased().split(whereSeparator: { !$0.isLetter && !$0.isNumber && $0 != "_" })
            where word.count >= 3 && word != "from" && word != "with" {
                let parts = word.split(separator: "_"), named = parts.filter { $0.contains(where: \.isLetter) }
                counts[String(word)] = parts.contains { vocabulary.contains(String($0)) } ? 1 : 0
                if !named.isEmpty { words[String(word)] = named.contains { vocabulary.contains(String($0)) } ? 1 : 0 }
            }
            body = sendsWords ? ["grounding": counts, "words": words] : ["grounding": counts]
        default:
            throw FixtureFailure.failed("unexpected request path")
        }
        let response = HTTPURLResponse(url: url, statusCode: 200, httpVersion: "HTTP/1.1", headerFields: nil)!
        return (try JSONSerialization.data(withJSONObject: body), response)
    }
}

@main
private struct LayoutRepairChecks {
    @MainActor
    static func main() async throws {
        let suite = "andantino-layout-repair-" + UUID().uuidString
        let defaults = UserDefaults(suiteName: suite)!
        defer { defaults.removePersistentDomain(forName: suite) }
        let folder = SearchViewModel.canonicalFolder(FileManager.default.temporaryDirectory)
            .path(percentEncoded: false)
        defaults.set([folder], forKey: "folders")
        defaults.set(folder, forKey: "activeFolder")

        func searched(_ typed: String, vocabulary: Set<String>, sendsWords: Bool = true) async throws -> String? {
            let session = FakeSession(folder: folder, vocabulary: vocabulary, sendsWords: sendsWords)
            let client = APIClient(port: 1, credential: EngineCredential(), session: session)
            let model = SearchViewModel(defaults: defaults, client: client)
            await model.checkStatus()
            guard model.canSearchActiveFolder else { throw FixtureFailure.failed("synthetic folder is not searchable") }
            model.query = typed
            await model.search()
            return model.searchedQuery
        }
        let vocabulary: Set<String> = [
            "question", "report", "йогурт", "net", "pay", "rent", "2024", "договор", "frn", "דוח",
            "tux", "תיק", "בית", "бок", "flag", "рф", "id", "лун",
        ]

        // (typed, what the results must belong to, why)
        let cases: [(typed: String, searched: String, name: String)] = [
            ("/וקדאןםמ", "question", "English typed on the Hebrew layout, where Q prints a slash"),
            ("/חוקימ", "йогурт", "Russian typed on the Hebrew layout, where й prints a slash"),
            ("/וקדאןםמ רקפםרא", "question report", "a word with the slash and one without"),
            ("מקא פשט /ושראקר", "net pay quarter", "the word with the slash is not indexed, two others are"),
            ("туе зфн 2024", "net pay 2024", "a year that is found must not block the repair"),
            ("туе зфн 2024_2025", "net pay 2024_2025", "a range of years that is found must not block it either"),
            (",he 2025", "תיק 2025", "a Hebrew word whose Latin letters are too few to be counted"),
            ("ch, 2025", "בית 2025", "another such word"),
            (",jr 2025", "бок 2025", "a Russian one"),
            (",he 2024", ",he 2024", "only the year was counted, and it is found"),
            ("кеп 2024", "кеп 2024", "a year alone is no evidence for another layout"),
            ("qqqq 2024", "qqqq 2024", "a year in the re-typed query is no evidence either"),
            ("2024", "2024", "digits only"),
            ("report 2024", "report 2024", "a correct query"),
            ("договор/2024", "договор/2024", "a correct Russian query with a slash"),
            ("reports/йогурт", "reports/йогурт", "mixed scripts"),
            ("акт/2024", "акт/2024", "an unindexed Cyrillic path stays although its re-reading is indexed"),
            ("דוח/2024", "דוח/2024", "a correct Hebrew path"),
            ("אוסף/2024", "אוסף/2024", "an unindexed Hebrew path stays although a part of its re-reading is indexed"),
            ("אוסף/מסמכים", "אוסף/מסמכים", "the same with two words"),
            ("אוסף/מסמך_אוסף", "אוסף/מסמך_אוסף", "the same when the indexed part is joined to the letter of the slash key"),
            ("אוסף/2024 _אוסף", "אוסף/2024 _אוסף", "the same when the indexed part is there twice, once after an underscore"),
            ("מסמכים/2023_2024", "מסמכים/2023_2024", "the slash joins the letters to a range of years, and a year is found"),
            ("קבלות/2023_2024", "קבלות/2023_2024", "another such path"),
            ("rfr;2023_2024", "rfr;2023_2024", "a semicolon joins them in the same way"),
            ("ьн_адфп", "my_flag", "a name with an underscore is still re-typed"),
            ("кузщке_2025", "report_2025", "the same when it ends in a year that no document holds"),
            ("туе_2024", "net_2024", "the same when a document holds the year"),
            ("шв_2025", "id_2025", "the same when its other part has two letters"),
            ("акщь_шв", "from_id", "the same when its parts are a stop word and two letters"),
            ("רקפםרא_2023 רקפםרא_2025 לקט", "report_2023 report_2025 key", "two names that differ in the year are two words, more than the one in Russian"),
            ("акт_РФ", "акт_РФ", "a correct name of which only the two letters are indexed"),
            ("12/2024", "12/2024", "a date"),
            ("htgjhn/2024", "htgjhn/2024", "a slash in Latin input is a path and stays as typed"),
            ("ghbdtn@example.test", "ghbdtn@example.test", "an address stays as typed"),
        ]
        var failures: [String] = []
        func check(_ result: String?, _ item: (typed: String, searched: String, name: String)) {
            guard result != item.searched else { return }
            failures.append("\(item.name): «\(item.typed)» searched as «\(result ?? "nothing")», expected «\(item.searched)»")
        }
        for item in cases { check(try await searched(item.typed, vocabulary: vocabulary), item) }

        // One word is known in each reading. The year is a word of its own only in the English one.
        let astronomy: Set<String> = ["key", "лун", "2024", "2025"]
        let files = [
            ("לקט 2024ץפגכ", "key 2024.pdf", "a file name, nothing in it was found as typed"),
            ("לקט 2024ץפגכ 2025", "key 2024.pdf 2025", "the same next to a year that was found"),
        ]
        for item in files { check(try await searched(item.0, vocabulary: astronomy), item) }

        let old = [
            ("кузщке", "report", "an engine that does not send `words`"),
            ("кузщке 2024", "кузщке 2024", "such an engine, and a year that is found"),
        ]
        for item in old { check(try await searched(item.0, vocabulary: vocabulary, sendsWords: false), item) }
        // A Latin path is never re-read, even when the other reading is indexed.
        if !QueryLayoutFixer.alternatives(for: "ujljdjq/jnxtn").isEmpty {
            failures.append("a Latin path produced another reading")
        }
        guard failures.isEmpty else {
            for failure in failures { print("FAIL \(failure)") }
            exit(1)
        }
        print("PASS keyboard-layout repair, \(cases.count + files.count + old.count) queries")
    }
}
