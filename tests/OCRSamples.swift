// Synthetic PDF fixtures. All scan pixels stay in memory until embedded in a PDF.
import AppKit
import CoreText
import Foundation

let english = [
    "Nectarine orchard invoice number 84962",
    "The orange trees will be harvested on Tuesday.",
    "Please take two crates to the orchard gate.",
    "Payment is due on Monday morning."
]
let russian = [
    "Малиновый сад",
    "Счёт за поставку номер 58271",
    "Отгрузка малины назначена на среду.",
    "Садовник проверит корзины в субботу."
]
let hebrew = [
    "גינת התפוזים",
    "חשבונית מספר 32619",
    "המשלוח יגיע ביום ראשון בבוקר",
    "נא להשאיר את הארגזים ליד השער"
]
let cover = [
    "Orchid greenhouse agreement 72941",
    "The orchid collection is in the greenhouse.",
    "Arrange your visit before the end of July.",
    "The original agreement will be kept on file."
]

let box = CGRect(x: 0, y: 0, width: 612, height: 792)

func draw(_ lines: [String], on context: CGContext, rotated: Bool = false) {
    context.setFillColor(gray: 1, alpha: 1)
    context.fill(box)
    context.saveGState()
    if rotated {
        context.translateBy(x: box.width, y: 0)
        context.rotate(by: .pi / 2)
    }
    for (index, phrase) in lines.enumerated() {
        let text = NSAttributedString(string: phrase, attributes: [
            .font: NSFont.systemFont(ofSize: 20), .foregroundColor: NSColor.black
        ])
        let line = CTLineCreateWithAttributedString(text)
        let width = CTLineGetTypographicBounds(line, nil, nil, nil)
        let x = hebrew.contains(phrase) ? 564 - width : 48
        context.textMatrix = .identity
        context.textPosition = CGPoint(x: x, y: (rotated ? 534 : 708) - CGFloat(index * 37))
        CTLineDraw(line, context)
    }
    context.restoreGState()
}

func scan(_ lines: [String], rotated: Bool = false) -> CGImage {
    let pixels = CGContext(
        data: nil, width: Int(box.width * 3), height: Int(box.height * 3),
        bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(),
        bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue
    )!
    pixels.scaleBy(x: 3, y: 3)
    draw(lines, on: pixels, rotated: rotated)
    return pixels.makeImage()!
}

enum Page {
    case text([String])
    case image(CGImage)
}

func write(_ name: String, _ pages: [Page]) {
    let url = URL(fileURLWithPath: CommandLine.arguments[1]).appendingPathComponent(name + ".pdf")
    var bounds = box
    let pdf = CGContext(url as CFURL, mediaBox: &bounds, nil)!
    for page in pages {
        pdf.beginPDFPage(nil)
        switch page {
        case .text(let lines): draw(lines, on: pdf)
        case .image(let image): pdf.draw(image, in: box)
        }
        pdf.endPDFPage()
    }
    pdf.closePDF()
}

var mixed: [Page] = [.text(cover)]
for (name, lines) in [("en", english), ("ru", russian), ("he", hebrew)] {
    let page = Page.image(scan(lines))
    write("text-" + name, [.text(lines)])
    write("scan-" + name, [page])
    mixed.append(page)
}
write("mixed", mixed)
write("multilingual", [.image(scan([english[0], russian[1], hebrew[1]]))])
write("blank", [.image(scan([]))])
write("rotated", [.image(scan([
    "Blueberry invoice number 75619",
    "Rotate this page to read the receipt.",
    "Please check the draft before printing."
], rotated: true))])
