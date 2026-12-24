import Foundation
import SwiftUI

/// How sure the engine's reranker is that a result answers the query.
enum MatchConfidence: String, Codable, Sendable {
    case strong, weak, none
}

struct SearchHit: Codable, Identifiable, Sendable {
    let path: String
    let headingPath: String?
    let text: String?
    let score: Double
    let startLine: Int?
    /// One-based location from OCR, never a verified PDF text match.
    let ocrPage: Int?
    /// The reranker band of this hit; nil from an engine that does not report it.
    var match: MatchConfidence?
    /// The document's language as the engine detected it: "ru", "he", "en".
    var lang: String?

    var id: String { path + String(startLine ?? 0) + String(score) }

    init(path: String, headingPath: String?, text: String?, score: Double, startLine: Int?,
         match: MatchConfidence? = nil, lang: String? = nil, ocrPage: Int? = nil) {
        self.path = path
        self.headingPath = headingPath
        self.text = text
        self.score = score
        self.startLine = startLine
        self.ocrPage = ocrPage
        self.match = match
        self.lang = lang
    }

    var fileURL: URL { URL(filePath: path) }
    var fileName: String { fileURL.lastPathComponent }
    var folderName: String { fileURL.deletingLastPathComponent().lastPathComponent }

    var title: String {
        let basename = (path as NSString).lastPathComponent
        if let heading = headingPath, !heading.isEmpty {
            return "\(heading) — \(basename)"
        }
        return basename
    }

    /// What a person calls the document: its first heading, or the file name
    /// without extension. The index prefixes every heading path with the file
    /// stem ("b01 dogovor arendy > Договор аренды квартиры"); that part repeats
    /// the file name shown under the title, so it is dropped.
    var documentTitle: String {
        let stem = fileURL.deletingPathExtension().lastPathComponent
        var parts = (headingPath ?? "").components(separatedBy: " > ")
            .map { $0.trimmingCharacters(in: .whitespaces) }
            .filter { !$0.isEmpty }
        if let first = parts.first, Self.slug(first) == Self.slug(stem) {
            parts.removeFirst()
        }
        return parts.first ?? stem
    }

    private static func slug(_ s: String) -> String {
        s.lowercased().replacing(/[-_\s]+/, with: " ")
    }

    struct MatchedLine: Equatable, Sendable {
        let text: String
        let fileLine: Int
        let terms: [String]
        /// False when no query word is on the line: the hit matched by meaning
        /// (often in another language), and the line is the document's first.
        var hasTermMatch: Bool = true
    }

    /// The line a hit matched. Line 0 of `text` is the synthetic heading path and
    /// line 1 is blank, so file lines start at index 2. A line scores one point per
    /// distinct query word found on it, compared by word stem so "договоре" finds
    /// "договора"; on a tie the earlier line wins.
    func matchedLine(grounding: [String: Int]?) -> MatchedLine? {
        guard let text else { return nil }
        let lines = text.components(separatedBy: "\n")
        // Every content word of the query, found or not: the full-text count is
        // exact-form, so "договоре: 0" still has "договора" on the page.
        let terms = Set((grounding ?? [:]).keys.filter { $0.count >= 3 }.map { $0.lowercased() }).sorted()

        func make(_ i: Int, matched: Bool) -> MatchedLine {
            MatchedLine(text: Self.plainText(lines[i]),
                        fileLine: (startLine ?? 1) + max(0, i - 2), terms: terms, hasTermMatch: matched)
        }

        var best: (index: Int, score: Int)?
        for i in lines.indices.dropFirst(1) {
            let score = terms.filter { !Self.wordRanges(of: $0, in: lines[i]).isEmpty }.count
            if score > (best?.score ?? 0) { best = (i, score) }
        }
        if let best { return make(best.index, matched: true) }

        // Matched by meaning: the first line that says something, not a
        // "Date: …" label, when the opening lines have one.
        let content = lines.indices.dropFirst(2).filter { !Self.plainText(lines[$0]).isEmpty }
        let sentence = content.prefix(8).first { Self.plainText(lines[$0]).count >= 40 }
        return (sentence ?? content.first).map { make($0, matched: false) }
    }

    /// The words of `text` that carry `term`, as whole-word ranges. Russian and
    /// English words must start with the term's stem ("аренды" finds
    /// "Арендатор", not "переаренда"); a Hebrew word may put up to two prefix
    /// letters in front (ו ה ב כ ל מ ש: "ועד" finds "וּבְועד", not "נועד").
    static func wordRanges(of term: String, in text: String) -> [Range<String.Index>] {
        let stem = Self.stem(term)
        guard !stem.isEmpty else { return [] }
        let hebrew = stem.unicodeScalars.contains { (0x0590...0x05FF).contains($0.value) }
        var out: [Range<String.Index>] = []
        var from = text.startIndex
        while let found = text.range(of: stem, options: .caseInsensitive, range: from..<text.endIndex) {
            var lower = found.lowerBound
            var upper = found.upperBound
            while lower > text.startIndex, text[text.index(before: lower)].isLetter {
                lower = text.index(before: lower)
            }
            while upper < text.endIndex, text[upper].isLetter {
                upper = text.index(after: upper)
            }
            let lead = text[lower..<found.lowerBound]
            let ok = hebrew ? lead.count <= 2 && lead.allSatisfy { "והבכלמש".contains($0) } : lead.isEmpty
            if ok { out.append(lower..<upper) }
            from = upper
        }
        return out
    }

    /// The matched line, read with the translated question's words when this
    /// document is in the translation's language and no typed word is on any
    /// of its lines: a Russian question finding an English receipt then shows
    /// the line about the deposit, not the receipt's first line.
    func matchedLine(grounding: [String: Int]?, translation: QueryTranslation?) -> MatchedLine? {
        let own = matchedLine(grounding: grounding)
        guard own?.hasTermMatch != true, let translation, lang == translation.lang else { return own }
        // Only words the index holds. The translation's full-text count is
        // stemmed, so its zero is a stop word or an absent word, never another
        // form of a present one; marking "the" on every line would be noise.
        let held = translation.grounding.filter { $0.value > 0 }
        guard let translated = matchedLine(grounding: held), translated.hasTermMatch else { return own }
        return translated
    }

    var matchedLine: String? {
        return matchedLine(grounding: nil)?.text
    }

    var lineNumber: Int { startLine ?? 0 }

    /// A query word reduced to the part its inflections share: Russian and
    /// English endings change ("договор", "договора", "договоре"), so long words
    /// lose their last two letters and five-letter words their last one. Hebrew
    /// inflects with prefixes, so it is left whole.
    static func stem(_ term: String) -> String {
        guard !isHebrew(term) else { return term }
        switch term.count {
        case 6...: return String(term.dropLast(2))
        case 5: return String(term.dropLast())
        default: return term
        }
    }

    /// Whether the word has a Hebrew letter or mark, or only letters in the Hebrew
    /// presentation forms. One such form in a word of other letters does not count.
    private static func isHebrew(_ word: String) -> Bool {
        if word.unicodeScalars.contains(where: { (0x0590...0x05FF).contains($0.value) }) { return true }
        let letters = word.filter(\.isLetter)
        return !letters.isEmpty && letters.unicodeScalars.allSatisfy { (0xFB1D...0xFB4F).contains($0.value) }
    }

    /// The line as a reader sees it: markdown emphasis, list bullets and heading
    /// marks removed, outer whitespace trimmed.
    static func plainText(_ line: String) -> String {
        var s = line.trimmingCharacters(in: .whitespacesAndNewlines)
        s = s.replacing(/^(#{1,6}\s+|[*+-]\s+)/, with: "")
        s = s.replacing("**", with: "").replacing("__", with: "")
        return s.trimmingCharacters(in: .whitespaces)
    }

    enum CodingKeys: String, CodingKey {
        case path
        case headingPath = "heading_path"
        case text
        case score
        case startLine = "start_line"
        case ocrPage = "ocr_page"
        case match
        case lang
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        path = try c.decode(String.self, forKey: .path)
        headingPath = try c.decodeIfPresent(String.self, forKey: .headingPath)
        text = try c.decodeIfPresent(String.self, forKey: .text)
        score = try c.decode(Double.self, forKey: .score)
        startLine = try c.decodeIfPresent(Int.self, forKey: .startLine)
        ocrPage = try c.decodeIfPresent(Int.self, forKey: .ocrPage)
        // An unknown band from a newer engine reads as "not reported", not as an error.
        match = (try? c.decodeIfPresent(String.self, forKey: .match)).flatMap { $0.flatMap(MatchConfidence.init) }
        lang = try c.decodeIfPresent(String.self, forKey: .lang)
    }
}

/// The question as the engine also asked it in another language, and how many
/// documents hold each word of that translation.
struct QueryTranslation: Codable, Sendable, Equatable {
    let lang: String
    let text: String
    let grounding: [String: Int]
}

struct SearchResponse: Codable, Sendable {
    let hits: [SearchHit]
    let verdict: String?
    let grounding: [String: Int]?
    /// The band of the best hit; nil from an engine that does not report it.
    var confidence: MatchConfidence?
    /// Nil when the question was searched only as typed.
    var translation: QueryTranslation?
    /// Near words for query words that no document holds.
    var suggestions: [QuerySuggestion]?

    init(hits: [SearchHit], verdict: String?, grounding: [String: Int]?, confidence: MatchConfidence? = nil,
         translation: QueryTranslation? = nil, suggestions: [QuerySuggestion]? = nil) {
        self.hits = hits
        self.verdict = verdict
        self.grounding = grounding
        self.confidence = confidence
        self.translation = translation
        self.suggestions = suggestions
    }

    enum CodingKeys: String, CodingKey {
        case hits, verdict, grounding, confidence, translation, suggestions
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        hits = try c.decode([SearchHit].self, forKey: .hits)
        verdict = try c.decodeIfPresent(String.self, forKey: .verdict)
        grounding = try c.decodeIfPresent([String: Int].self, forKey: .grounding)
        confidence = (try? c.decodeIfPresent(String.self, forKey: .confidence)).flatMap { $0.flatMap(MatchConfidence.init) }
        // A malformed translation costs the marked words, not the results.
        translation = (try? c.decodeIfPresent(QueryTranslation.self, forKey: .translation)) ?? nil
        suggestions = (try? c.decodeIfPresent([QuerySuggestion].self, forKey: .suggestions)) ?? nil
    }
}

/// A query word that no document holds and a word one typing error away that one does.
struct QuerySuggestion: Codable, Equatable, Sendable {
    /// The missing word as `grounding` names it.
    let word: String
    let near: String
    /// Where the word stands in the query sent to the engine, in Unicode scalars.
    let at: [Int]
}

struct GroundingResponse: Codable, Sendable {
    let grounding: [String: Int]
    /// The words with a letter, each counted without the numbers in it: `report_2025`
    /// is not found when documents have only the year. An older engine does not send it.
    let words: [String: Int]?
}

struct ServerStatus: Codable, Sendable {
    let indexing: Bool
    let docCount: Int
    /// The last index run's failure, if it failed.
    let error: String?

    enum CodingKeys: String, CodingKey {
        case indexing
        case docCount = "doc_count"
        case error
    }
}

extension LayoutDirection {
    /// Right-to-left when Hebrew letters outnumber the others, so a Hebrew line
    /// reads from the right edge in a Russian or English window, and back.
    static func ofText(_ text: String) -> LayoutDirection {
        var hebrew = 0, other = 0
        for scalar in text.unicodeScalars where CharacterSet.letters.contains(scalar) {
            if (0x0590...0x05FF).contains(scalar.value) { hebrew += 1 } else { other += 1 }
        }
        return hebrew > other ? .rightToLeft : .leftToRight
    }
}

struct LibraryReadiness: Decodable, Sendable {
    struct Skip: Decodable, Sendable, Identifiable {
        let reason: String
        let count: Int
        var id: String { reason }
    }

    enum OCRIssue: String, CaseIterable, Sendable {
        case helper = "ocr-helper-unavailable"
        case languages = "ocr-languages-unavailable"
    }

    let folder: String?
    let checkedAt: String?
    let ready: Int?
    let total: Int?
    let newCount: Int?
    let changed: Int?
    let removed: Int?
    let skipped: [Skip]
    let scopeNotes: [String]?

    var scopeTooLarge: Bool { scopeNotes?.contains("scope-too-large") == true }

    // A usable PDF can report a scope warning without being skipped.
    var ocrIssues: [OCRIssue] {
        OCRIssue.allCases.filter { issue in
            scopeNotes?.contains(issue.rawValue) == true
                || skipped.contains { $0.count > 0 && $0.reason == issue.rawValue }
        }
    }

    // The engine keeps only the latest completed scan. Switching back to a
    // previously scanned folder can therefore also report "never-scanned".
    var needsRescan: Bool {
        scopeNotes?.contains { $0 == "never-scanned" || $0 == "scan-incomplete" } == true
    }

    var permitsSearch: Bool {
        !scopeTooLarge && !needsRescan && scopeNotes?.contains("scan-failed") != true && (ready ?? 0) > 0
    }

    enum CodingKeys: String, CodingKey {
        case folder, ready, total, changed, removed, skipped
        case checkedAt = "checked_at"
        case newCount = "new"
        case scopeNotes = "scope_notes"
    }

    var checkedDate: Date? {
        checkedAt.flatMap { ISO8601DateFormatter().date(from: $0) }
    }
}

struct SourceCheck: Equatable {
    enum Outcome: Equatable {
        case pageVerified(Int)
        case openedWithoutPage
        case unavailable
    }

    let outcome: Outcome
    let checkedAt: Date
}

/// Missing-file advice belongs to the current results. An independent engine
/// failure survives dismissal of that advice or a change of folder.
struct SearchErrors {
    var engine: String?
    var missingSourcePath: String?

    var message: String? {
        guard missingSourcePath != nil else { return engine }
        return String(localized: "This source is unavailable. Choose “Can I search?”, then “Rescan Folder” and search again.")
    }

    mutating func clearMissingSource(ifMatching path: String? = nil) {
        if path == nil || path == missingSourcePath { missingSourcePath = nil }
    }

    mutating func dismiss() {
        if missingSourcePath != nil { clearMissingSource() }
        else { engine = nil }
    }
}
