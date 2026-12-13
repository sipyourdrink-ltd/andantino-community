// A single bounded page per process. Raster data stays in memory.
import CoreGraphics
import Foundation
import ImageIO
import Vision

enum Failure: Error { case input, render, encode }

func raster(_ path: String, page number: Int, rotation: Int32) throws -> CGImage {
    guard let pdf = CGPDFDocument(URL(fileURLWithPath: path) as CFURL),
          !pdf.isEncrypted, number > 0, number <= pdf.numberOfPages,
          let page = pdf.page(at: number) else { throw Failure.input }
    let box = page.getBoxRect(.cropBox)
    guard box.width.isFinite, box.height.isFinite,
          box.width >= 1, box.height >= 1 else { throw Failure.input }
    let scale = min(3, 2700 / max(box.width, box.height))
    let swap = (page.rotationAngle + rotation) % 180 != 0
    let width = Int(((swap ? box.height : box.width) * scale).rounded())
    let height = Int(((swap ? box.width : box.height) * scale).rounded())
    guard width > 0, height > 0,
          let context = CGContext(data: nil, width: width, height: height,
                                  bitsPerComponent: 8, bytesPerRow: 0,
                                  space: CGColorSpaceCreateDeviceGray(),
                                  bitmapInfo: CGImageAlphaInfo.none.rawValue)
    else { throw Failure.render }
    let area = CGRect(x: 0, y: 0, width: width, height: height)
    context.setFillColor(gray: 1, alpha: 1)
    context.fill(area)
    context.concatenate(page.getDrawingTransform(.cropBox, rect: area,
                                                 rotate: rotation, preserveAspectRatio: true))
    context.interpolationQuality = .none
    context.drawPDFPage(page)
    guard let image = context.makeImage() else { throw Failure.render }
    return image
}

func recognize(_ image: CGImage) throws -> (String, Int32) {
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .fast
    let supported = try request.supportedRecognitionLanguages()
    let preferred = ["en-US", "ru-RU", "he-IL"].filter { supported.contains($0) }
    if !preferred.isEmpty { request.recognitionLanguages = preferred }
    let angles: [(CGImagePropertyOrientation, Int32)] = [(.up, 0), (.right, 90), (.left, 270)]
    for (orientation, degrees) in angles {
        let handler = VNImageRequestHandler(cgImage: image, orientation: orientation, options: [:])
        try handler.perform([request])
        let lines = (request.results ?? []).compactMap { $0.topCandidates(1).first?.string }
        let text = lines.joined(separator: "\n")
        if !text.isEmpty { return (text, degrees) }
    }
    return ("", 0)
}

func run() throws -> Data {
    let args = CommandLine.arguments
    guard args.count == 4, let page = Int(args[3]),
          ["vision", "scan", "gray", "gray90", "gray270"].contains(args[1]) else { throw Failure.input }
    let rotation: Int32 = args[1] == "gray90" ? 90 : (args[1] == "gray270" ? 270 : 0)
    let image = try raster(args[2], page: page, rotation: rotation)
    if args[1] == "scan" || args[1] == "vision" {
        let (text, angle) = try recognize(image)
        let prefix = args[1] == "scan" ? "\(angle)\n" : ""
        return Data((prefix + text).utf8)
    }
    guard let pixels = image.dataProvider?.data as Data?,
          image.bitsPerPixel == 8 else { throw Failure.encode }
    var data = Data("\(image.width) \(image.height) \(image.bytesPerRow)\n".utf8)
    data.append(pixels)
    return data
}

DispatchQueue.global(qos: .userInitiated).async {
    do {
        FileHandle.standardOutput.write(try run())
        exit(0)
    } catch {
        // Never log the document path or the recognized text.
        exit(1)
    }
}
dispatchMain()
