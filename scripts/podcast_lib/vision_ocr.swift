// Prints the text lines macOS Vision reads in one image, one per line, top to bottom. Usage: vision_ocr <image>
import Foundation
import Vision
import AppKit

guard CommandLine.arguments.count == 2,
      let image = NSImage(contentsOfFile: CommandLine.arguments[1]),
      let cg = image.cgImage(forProposedRect: nil, context: nil, hints: nil) else {
    FileHandle.standardError.write("cannot read the image\n".data(using: .utf8)!)
    exit(2)
}
let request = VNRecognizeTextRequest()
request.recognitionLevel = .accurate
request.usesLanguageCorrection = false
do {
    try VNImageRequestHandler(cgImage: cg, options: [:]).perform([request])
} catch {
    FileHandle.standardError.write("Vision failed: \(error)\n".data(using: .utf8)!)
    exit(3)
}
let obs = (request.results ?? []).sorted { $0.boundingBox.minY > $1.boundingBox.minY }
for o in obs { if let t = o.topCandidates(1).first { print(t.string) } }
