import PDFKit
import SwiftUI

struct SourceSelection: Identifiable {
    let id = UUID()
    let url: URL
    let quote: String?
    let folder: URL
    let ocrPage: Int?

    func scanIndex(pageCount: Int) -> Int? {
        guard let ocrPage, ocrPage > 0, ocrPage <= pageCount else { return nil }
        return ocrPage - 1
    }
}

enum PDFSourcePageMatch {
    static func page(in document: PDFDocument, for quote: String?) -> Int? {
        guard let quote else { return nil }
        let needle = normalized(quote)
        guard needle.count >= 12 else { return nil }
        var found: Int?
        for index in 0..<document.pageCount {
            guard let text = document.page(at: index)?.string, normalized(text).contains(needle) else { continue }
            if found != nil { return nil }
            found = index
        }
        return found
    }

    private static func normalized(_ text: String) -> String {
        text.split(whereSeparator: \.isWhitespace).joined(separator: " ").lowercased()
    }
}

struct SourcePDFView: View {
    @Environment(\.dismiss) private var dismiss
    let source: SourceSelection
    let didCheck: (SourceCheck.Outcome, URL) -> Void

    @State private var loadFinished = false
    @State private var document: PDFDocument?
    @State private var matchedPage: Int?
    @State private var shownPage = 0

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                VStack(alignment: .leading, spacing: 4) {
                    Text(source.url.lastPathComponent)
                        .font(.headline)
                        .textSelection(.enabled)
                        .accessibilityAddTraits(.isHeader)
                    if let document, let scan = source.scanIndex(pageCount: document.pageCount) {
                        Text("OCR · page \(scan + 1). Check the text against the scan.")
                    } else if let matchedPage {
                        Text("Matched text on page \(matchedPage + 1)")
                    } else if document != nil {
                        Text("Matched page unavailable. You can browse this PDF.")
                    }
                }
                Spacer()
                Button("Done") { dismiss() }
                    .keyboardShortcut(.cancelAction)
            }
            .padding(14)
            Divider()
            if let document, document.pageCount > 0 {
                PDFDocumentPane(document: document, pageIndex: shownPage)
                    .accessibilityLabel("Source document")
                    .frame(minHeight: 350)
                Divider()
                HStack {
                    Button("Previous Page") { shownPage -= 1 }
                        .disabled(shownPage == 0)
                    Text("Page \(shownPage + 1) of \(document.pageCount)")
                        .monospacedDigit()
                    Button("Next Page") { shownPage += 1 }
                        .disabled(shownPage + 1 >= document.pageCount)
                }
                .padding(10)
            } else {
                Group {
                    if loadFinished {
                        ContentUnavailableView("Could not open the PDF", systemImage: "doc.badge.exclamationmark")
                    } else {
                        ProgressView("Locating the matched page…")
                    }
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
        .frame(minWidth: 540, minHeight: 490)
        .task(id: source.id) {
            let url = source.url
            let quote = source.quote
            // A native page elsewhere in a mixed PDF may repeat the OCR snippet.
            // Never use that coincidence to claim the scanned page was verified.
            var nativePage: Int?
            if source.ocrPage == nil, let quote {
                nativePage = await Task.detached(priority: .userInitiated) {
                    PDFDocument(url: url).flatMap { PDFSourcePageMatch.page(in: $0, for: quote) }
                }.value
            }
            guard !Task.isCancelled else { return }
            let opened = PDFDocument(url: url)
            let count = opened?.pageCount ?? 0
            let page = nativePage.flatMap { (0..<count).contains($0) ? $0 : nil }
            document = opened
            matchedPage = page
            shownPage = source.scanIndex(pageCount: count) ?? page ?? 0
            loadFinished = true
            let outcome: SourceCheck.Outcome = if count == 0 {
                .unavailable
            } else if let page {
                .pageVerified(page + 1)
            } else {
                .openedWithoutPage
            }
            didCheck(outcome, source.folder)
        }
    }
}

private struct PDFDocumentPane: NSViewRepresentable {
    let document: PDFDocument
    let pageIndex: Int

    func makeNSView(context: Context) -> PDFView {
        let view = PDFView()
        view.displayMode = .singlePage
        view.autoScales = true
        return view
    }

    func updateNSView(_ view: PDFView, context: Context) {
        if view.document !== document {
            view.document = document
        }
        if let page = document.page(at: pageIndex), view.currentPage !== page {
            view.go(to: page)
        }
    }
}
