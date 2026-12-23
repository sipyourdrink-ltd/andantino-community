import Foundation

private enum FixtureFailure: Error { case failed(String) }

/// Stands in for the engine. `/api/grounding` counts the words of three or more
/// characters against a fixed vocabulary, as the engine does against its index:
/// a combining mark ends a word, `_` does not, and a word with `_` is found when
/// any of its parts is. Unlike the engine it has no stop words.
/// No task is sent to URLSession and no network listener is created.
private actor FakeSession: URLSessionProtocol {
    private let folder: String
    private let vocabulary: Set<String>

    init(folder: String, vocabulary: Set<String>) {
        self.folder = folder
        self.vocabulary = vocabulary
    }

    private static func isWordScalar(_ scalar: Unicode.Scalar) -> Bool {
        switch scalar.properties.generalCategory {
        case .uppercaseLetter, .lowercaseLetter, .titlecaseLetter, .modifierLetter, .otherLetter,
             .decimalNumber, .letterNumber, .otherNumber: true
        default: scalar == "_"
        }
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
            var counts: [String: Int] = [:]
            for scalars in query.lowercased().unicodeScalars.split(whereSeparator: { !Self.isWordScalar($0) })
            where scalars.count >= 3 {
                let word = String(scalars)
                counts[word] = word.split(separator: "_").contains { vocabulary.contains(String($0)) } ? 1 : 0
            }
            body = ["grounding": counts]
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

        let session = FakeSession(folder: folder, vocabulary: [
            "question", "report", "йогурт", "net", "pay", "rent", "2024", "договор", "frn", "דוח",
            "tux", "תיק", "בית", "бок", "flag",
        ])
        let client = APIClient(port: 1, credential: EngineCredential(), session: session)
        let model = SearchViewModel(defaults: defaults, client: client)
        await model.checkStatus()
        guard model.canSearchActiveFolder else { throw FixtureFailure.failed("synthetic folder is not searchable") }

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
            ("אוסף/דוח_אוסף", "אוסף/דוח_אוסף", "the same when the indexed part is joined to the letter of the slash key"),
            ("מסמכים/2023_2024", "מסמכים/2023_2024", "the slash joins the letters to a range of years, and a year is found"),
            ("קבלות/2023_2024", "קבלות/2023_2024", "another such path"),
            ("rfr;2023_2024", "rfr;2023_2024", "a semicolon joins them in the same way"),
            ("ьн_адфп", "my_flag", "a name with an underscore is still re-typed"),
            ("שָׁלוֹם 2024", "שָׁלוֹם 2024", "a word with vowel points is not counted, only the year is"),
            ("12/2024", "12/2024", "a date"),
            ("htgjhn/2024", "htgjhn/2024", "a slash in Latin input is a path and stays as typed"),
            ("ghbdtn@example.test", "ghbdtn@example.test", "an address stays as typed"),
        ]
        var failures: [String] = []
        for item in cases {
            model.query = item.typed
            await model.search()
            if model.searchedQuery != item.searched {
                failures.append("\(item.name): «\(item.typed)» searched as «\(model.searchedQuery ?? "nothing")», expected «\(item.searched)»")
            }
        }
        // A Latin path is never re-read, even when the other reading is indexed.
        if !QueryLayoutFixer.alternatives(for: "ujljdjq/jnxtn").isEmpty {
            failures.append("a Latin path produced another reading")
        }
        guard failures.isEmpty else {
            for failure in failures { print("FAIL \(failure)") }
            exit(1)
        }
        print("PASS keyboard-layout repair, \(cases.count) queries")
    }
}
