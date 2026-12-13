import SwiftUI

struct ResultRow: View {
    @Environment(\.layoutDirection) private var windowDirection
    let hit: SearchHit
    let grounding: [String: Int]
    var translation: QueryTranslation?
    /// The language the query was typed in ("ru", "he", "en"); a document in
    /// another language says so, which is why it matched without the words.
    var queryLanguage: String?
    var isBestMatch = false
    var onPreview: (() -> Void)?

    var body: some View {
        let match = hit.matchedLine(grounding: grounding, translation: translation)
        VStack(alignment: .leading, spacing: 4) {
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                Image(systemName: Self.symbol(for: hit.fileURL))
                    .foregroundStyle(.secondary)
                    .accessibilityHidden(true)
                Text(hit.documentTitle)
                    .font(.headline)
                    .lineLimit(1)
                    .truncationMode(.middle)
                if isBestMatch {
                    Text("Best match")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(.tint)
                }
            }

            if let match {
                Group {
                    if match.hasTermMatch {
                        Text(Self.highlighted(match))
                    } else {
                        // Primary, not secondary: the system's secondary label is
                        // 3.95:1 on white, under the 4.5:1 body text needs. The
                        // caption below says the line matched by meaning.
                        Text(Self.bindingDigitGroups(match.text))
                    }
                }
                .font(.body)
                .lineLimit(3)
                .multilineTextAlignment(Self.snippetAlignment(text: match.text, window: windowDirection))
                .frame(maxWidth: .infinity,
                       alignment: Self.snippetAlignment(text: match.text, window: windowDirection) == .leading
                           ? .leading : .trailing)
                .environment(\.layoutDirection, LayoutDirection.ofText(match.text))
            }

            ViewThatFits(in: .horizontal) {
                HStack(spacing: 8) {
                    sourceMetadata(match)
                        .fixedSize(horizontal: true, vertical: false)
                    Spacer(minLength: 4)
                    previewButton
                }
                VStack(alignment: .leading, spacing: 6) {
                    sourceMetadata(match)
                    previewButton
                }
            }
        }
        .padding(.vertical, 6)
        .contentShape(Rectangle())
        .accessibilityActions {
            if let onPreview {
                Button("Preview Source", action: onPreview)
            }
        }
    }

    @ViewBuilder
    private var previewButton: some View {
        if let onPreview {
            Button("Preview Source", action: onPreview)
                .buttonStyle(.bordered)
                .controlSize(.small)
                .foregroundStyle(.primary)
                .accessibilityLabel(Text("Preview \(hit.fileName)"))
                .fixedSize()
        }
    }

    private func sourceMetadata(_ match: SearchHit.MatchedLine?) -> some View {
        HStack(spacing: 4) {
            Text(hit.fileName)
                .lineLimit(1)
                .truncationMode(.middle)
            Text(verbatim: "·").accessibilityHidden(true)
            Text(hit.folderName)
                .lineLimit(1)
            if let page = hit.ocrPage {
                Text(verbatim: "·").accessibilityHidden(true)
                if page > 0 {
                    Text("OCR · page \(page)").monospacedDigit()
                } else {
                    Text(verbatim: "OCR")
                }
            } else if let match, match.hasTermMatch {
                Text(verbatim: "·").accessibilityHidden(true)
                Text("line \(match.fileLine)")
                    .monospacedDigit()
            }
            if let match, !match.hasTermMatch {
                Text(verbatim: "·").accessibilityHidden(true)
                Text("similar in meaning")
            }
            if let language = languageNote {
                Text(verbatim: "·").accessibilityHidden(true)
                Text(language)
            }
        }
        .font(.caption)
        .foregroundStyle(.secondary)
        .help(hit.path)
    }

    /// "in Russian" when the document's language is not the query's.
    private var languageNote: LocalizedStringKey? {
        guard let lang = hit.lang, let queryLanguage, lang != queryLanguage else { return nil }
        switch lang {
        case "ru": return "in Russian"
        case "he": return "in Hebrew"
        case "en": return "in English"
        default: return nil
        }
    }

    /// The line keeps its own writing direction, so its words read in order,
    /// but sits on the row's edge: an English line in a Hebrew window lines up
    /// with its right-aligned title instead of the far left. The alignment is
    /// applied inside the line's own direction, where trailing is the window's
    /// leading edge when the two differ.
    static func snippetAlignment(text: String, window: LayoutDirection) -> TextAlignment {
        LayoutDirection.ofText(text) == window ? .leading : .trailing
    }

    static func symbol(for url: URL) -> String {
        switch url.pathExtension.lowercased() {
        case "pdf": "doc.richtext"
        case "jpg", "jpeg", "png", "heic", "tiff": "photo"
        case "xls", "xlsx", "csv", "numbers": "tablecells"
        default: "doc.text"
        }
    }

    /// A plain space between digit groups ("20 000") splits the number into two runs in a
    /// right-to-left line, and they are shown reordered ("000 20"); a no-break space keeps one run.
    static func bindingDigitGroups(_ text: String) -> String {
        text.replacing(/(\d) (?=\d{3}(?!\d))/) { match in "\(match.output.1)\u{00A0}" }
    }

    /// The line with every word that carries a query word marked as with a
    /// highlighter (see `SearchHit.wordRanges` for what counts as carrying it).
    static func highlighted(_ match: SearchHit.MatchedLine) -> AttributedString {
        let text = bindingDigitGroups(match.text)
        var attributed = AttributedString(text)
        for term in match.terms {
            for word in SearchHit.wordRanges(of: term, in: text) {
                if let range = Range(word, in: attributed) {
                    attributed[range].backgroundColor = Theme.markerBackground
                    attributed[range].foregroundColor = Theme.markerText
                }
            }
        }
        return attributed
    }
}
