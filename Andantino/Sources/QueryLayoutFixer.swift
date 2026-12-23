import Foundation

enum LayoutScript: String, CaseIterable, Sendable {
    case latin, cyrillic, hebrew
}

enum QueryLayoutFixer {

    private static let keyMapping: [(us: Character, ru: Character, he: Character)] = [
        ("`", "ё", ";"), ("[", "х", "]"), ("]", "ъ", "["), (",", "б", "ת"),
        ("a", "ф", "ש"), ("b", "и", "נ"), ("c", "с", "ב"), ("d", "в", "ג"),
        ("e", "у", "ק"), ("f", "а", "כ"), ("g", "п", "ע"), ("h", "р", "י"),
        ("i", "ш", "ן"), ("j", "о", "ח"), ("k", "л", "ל"), ("l", "д", "ך"),
        ("m", "ь", "צ"), ("n", "т", "מ"), ("o", "щ", "ם"), ("p", "з", "פ"),
        ("q", "й", "/"), ("r", "к", "ר"), ("s", "ы", "ד"), ("t", "е", "א"),
        ("u", "г", "ו"), ("v", "м", "ה"), ("w", "ц", "׳"), ("x", "ч", "ס"),
        ("y", "н", "ט"), ("z", "я", "ז"), (".", "ю", "ץ"), ("'", "э", ","),
        (";", "ж", "ף")
    ]

    private static let shiftedPunctuationMapping: [(us: Character, ru: Character)] = [
        ("~", "Ё"), ("{", "Х"), ("}", "Ъ"), ("<", "Б"), (">", "Ю"), ("\"", "Э"), (":", "Ж")
    ]

    private static let usToRu: [Character: Character] = {
        var map = [Character: Character]()
        for (us, ru, _) in keyMapping {
            map[us] = ru
            if us.isLetter { map[us.uppercased().first!] = ru.uppercased().first! }
        }
        for (us, ru) in shiftedPunctuationMapping {
            map[us] = ru
        }
        return map
    }()

    private static let ruToUs: [Character: Character] = {
        var map = [Character: Character]()
        for (us, ru, _) in keyMapping {
            map[ru] = us
            if us.isLetter { map[ru.uppercased().first!] = us.uppercased().first! }
        }
        for (us, ru) in shiftedPunctuationMapping {
            map[ru] = us
        }
        return map
    }()

    private static let usToHe: [Character: Character] = {
        var map = [Character: Character]()
        for (us, _, he) in keyMapping {
            map[us] = he
            if us.isLetter { map[us.uppercased().first!] = he }
        }
        for (us, _) in shiftedPunctuationMapping {
            if let unshiftedUs = unshifted(us), let he = map[unshiftedUs] {
                map[us] = he
            }
        }
        return map
    }()

    private static let heToUs: [Character: Character] = {
        var map = [Character: Character]()
        for (us, _, he) in keyMapping {
            map[he] = us
        }
        return map
    }()

    private static let ruToHe: [Character: Character] = {
        var map = [Character: Character]()
        for (_, ru, he) in keyMapping {
            map[ru] = he
            map[ru.uppercased().first!] = he
        }
        for (us, ru) in shiftedPunctuationMapping {
            if let unshiftedUs = unshifted(us) {
                if let he = usToHe[unshiftedUs] {
                    map[ru] = he
                }
            }
        }
        return map
    }()

    private static let heToRu: [Character: Character] = {
        var map = [Character: Character]()
        for (_, ru, he) in keyMapping {
            map[he] = ru
        }
        return map
    }()

    private static func unshifted(_ char: Character) -> Character? {
        switch char {
        case "~": return "`"
        case "{": return "["
        case "}": return "]"
        case "<": return ","
        case ">": return "."
        case "\"": return "'"
        case ":": return ";"
        default: return nil
        }
    }

    private static func isLatinLetter(_ char: Character) -> Bool {
        char.isASCII && char.isLetter
    }

    private static func isCyrillicLetter(_ char: Character) -> Bool {
        ("а"..."я").contains(char) || ("А"..."Я").contains(char) || char == "ё" || char == "Ё"
    }

    private static func isHebrewLetter(_ char: Character) -> Bool {
        (0x05D0...0x05EA).contains(char.unicodeScalars.first?.value ?? 0)
    }

    static func dominantScript(of text: String) -> LayoutScript? {
        let letters = text.filter(\.isLetter)
        guard letters.count >= 2 else { return nil }

        let latinCount = letters.filter(isLatinLetter).count
        let cyrillicCount = letters.filter(isCyrillicLetter).count
        let hebrewCount = letters.filter(isHebrewLetter).count

        let totalLetters = letters.count

        if Double(latinCount) / Double(totalLetters) >= 0.85 {
            return .latin
        } else if Double(cyrillicCount) / Double(totalLetters) >= 0.85 {
            return .cyrillic
        } else if Double(hebrewCount) / Double(totalLetters) >= 0.85 {
            return .hebrew
        }
        return nil
    }

    static func convert(_ text: String, from: LayoutScript, to: LayoutScript) -> String {
        guard from != to else { return text }

        let map: [Character: Character]
        switch (from, to) {
        case (.latin, .cyrillic): map = usToRu
        case (.cyrillic, .latin): map = ruToUs
        case (.latin, .hebrew): map = usToHe
        case (.hebrew, .latin): map = heToUs
        case (.cyrillic, .hebrew): map = ruToHe
        case (.hebrew, .cyrillic): map = heToRu
        default: return text
        }

        return text.components(separatedBy: .whitespacesAndNewlines).map { token in
            if token.allSatisfy({ !$0.isLetter }) {
                return token
            }
            return String(token.map { map[$0] ?? $0 })
        }.joined(separator: " ")
    }

    /// The query to count words of. The engine counts a word with `_` when the
    /// index holds any part of it, so `report_2025` would count for the year alone.
    /// Its numbers are replaced with `_`: the other parts, short ones too, still count.
    ///
    /// A word is what `_WORD_RE` in kb_query.py takes for one: a combining mark ends it,
    /// unless it is a Cyrillic one. So the text is read by scalars, not by characters.
    static func wordsToCount(in query: String) -> String {
        let word = /[\p{L}\p{N}_\u{0400}-\u{04FF}]+/.matchingSemantics(.unicodeScalar)
        return query.replacing(word) { match in
            let parts = match.output.unicodeScalars.split(separator: "_", omittingEmptySubsequences: false)
            guard parts.count > 1, parts.contains(where: hasLetter) else { return String(match.output) }
            return parts.map { hasLetter($0) ? String($0) : String(repeating: "_", count: $0.count) }.joined(separator: "_")
        }
    }

    private static func hasLetter(_ part: Substring.UnicodeScalarView) -> Bool {
        part.contains(where: \.properties.isAlphabetic)
    }

    /// A re-typed query to count words of. The slash of the typed one can join two
    /// parts of a path, so there each part of a word with `_` counts for itself.
    static func wordsToCount(in query: String, typed: String) -> String {
        typed.contains("/") ? query.replacingOccurrences(of: "_", with: " ", options: .literal) : wordsToCount(in: query)
    }

    /// Whether the index holds none of the typed words. Digits are the same in
    /// every layout, so a year that is found says nothing about the words. The
    /// engine does not count words under three characters: when it counted
    /// numbers only, they decide.
    static func isUnknown(_ grounding: [String: Int]) -> Bool {
        let words = grounding.filter { $0.key.contains(where: \.isLetter) }
        let judged = words.isEmpty ? grounding : words
        return !judged.isEmpty && judged.values.allSatisfy { $0 == 0 }
    }

    /// How many words of a re-typed query the index holds. A slash in Hebrew
    /// input is the Q key or a path separator. Part of a path can be a word in
    /// another layout by chance, so one word is enough only if it has the letter
    /// of that key.
    static func knownWords(in grounding: [String: Int], typed: String, script: LayoutScript) -> Int {
        let known = grounding.filter { $0.value > 0 && $0.key.contains(where: \.isLetter) }
        if typed.contains("/"), known.count == 1,
           let letter = (script == .latin ? heToUs : heToRu)["/"],
           !known.keys.contains(where: { $0.contains(letter) }) {
            return 0
        }
        return known.count
    }

    static func alternatives(for query: String) -> [(script: LayoutScript, text: String)] {
        // A slash marks a path. In Hebrew-script input it can also be the Q key of
        // the macOS Hebrew layout; `knownWords` tells which.
        guard let sourceScript = dominantScript(of: query),
              !query.contains("@"),
              !query.contains("://"),
              sourceScript == .hebrew || !query.contains("/"),
              !query.contains("\\")
        else {
            return []
        }

        var result: [(script: LayoutScript, text: String)] = []

        let targetScripts: [LayoutScript] = [.cyrillic, .latin, .hebrew]

        for targetScript in targetScripts where targetScript != sourceScript {
            let convertedText = convert(query, from: sourceScript, to: targetScript)
            
            if convertedText == query {
                continue
            }

            let letters = convertedText.filter(\.isLetter)
            guard letters.count > 0 else { continue }
            
            let targetScriptLettersCount: Int
            switch targetScript {
            case .latin: targetScriptLettersCount = letters.filter(isLatinLetter).count
            case .cyrillic: targetScriptLettersCount = letters.filter(isCyrillicLetter).count
            case .hebrew: targetScriptLettersCount = letters.filter(isHebrewLetter).count
            }

            if Double(targetScriptLettersCount) / Double(letters.count) >= 0.85 {
                result.append((script: targetScript, text: convertedText))
            }
        }
        return result
    }
}
