// zw-ocr: read the text of scanned PDF pages with Apple's Vision framework.
// Usage: zw-ocr <file.pdf> [de-DE,en-US] [firstPage lastPage]   (pages 1-based, inclusive)
//
// Prints one JSON object per line: {"pages":N} first, then one object per page.
// On macOS 26+ the document reader is used (RecognizeDocumentsRequest): it understands page
// structure and returns paragraphs, with a "title" flag for headings it recognises:
//   {"page":i,"w":W,"h":H,"mode":"doc","paras":[{"lines":[...],"x0","y0","x1","y1","lh","title"}]}
// Older systems, and programs built with developer tools older than Xcode 26, use plain line recognition:
//   {"page":i,"w":W,"h":H,"lines":[{"t":text,"x0":..,"y0":..,"x1":..,"y1":..}]}
// Coordinates are PDF points with the origin at the top-left of the page.
import AppKit
import Foundation
import PDFKit
import Vision

func emit(_ obj: [String: Any]) {
    if let d = try? JSONSerialization.data(withJSONObject: obj), let s = String(data: d, encoding: .utf8) {
        print(s)
        fflush(stdout)
    }
}

let args = CommandLine.arguments
guard args.count >= 2 else { emit(["error": "usage: zw-ocr file.pdf [langs] [first last]"]); exit(2) }
let langs = args.count >= 3 ? args[2].split(separator: ",").map(String.init) : ["de-DE", "en-US"]
guard let doc = PDFDocument(url: URL(fileURLWithPath: args[1])) else { emit(["error": "cannot open PDF"]); exit(1) }
let first = args.count >= 5 ? max(1, Int(args[3]) ?? 1) : 1
let last = args.count >= 5 ? min(doc.pageCount, Int(args[4]) ?? doc.pageCount) : doc.pageCount

func render(_ page: PDFPage) -> (CGImage?, CGFloat, CGFloat) {
    var box = page.bounds(for: .mediaBox)
    if page.rotation % 180 != 0 { box = NSRect(x: 0, y: 0, width: box.height, height: box.width) }
    let scale = min(3.0, 2600.0 / max(box.width, box.height))
    let img = page.thumbnail(of: NSSize(width: box.width * scale, height: box.height * scale), for: .mediaBox)
    var rect = NSRect(origin: .zero, size: img.size)
    return (img.cgImage(forProposedRect: &rect, context: nil, hints: nil), box.width, box.height)
}

// --- macOS 26+: document reader -------------------------------------------------------
// It is unknown to developer tools before Xcode 26 (Swift 6.2), so they leave it out. -D PLAIN_OCR does the same, for the tests.
#if compiler(>=6.2) && !PLAIN_OCR
@available(macOS 26.0, *)
func readDocumentPage(_ cg: CGImage, _ w: CGFloat, _ h: CGFloat) async -> [[String: Any]]? {
    var req = RecognizeDocumentsRequest()
    req.textRecognitionOptions.recognitionLanguages = langs.map { Locale.Language(identifier: $0) }
    req.textRecognitionOptions.useLanguageCorrection = true
    req.textRecognitionOptions.automaticallyDetectLanguage = false
    guard let observations = try? await req.perform(on: cg) else { return nil }
    var out: [[String: Any]] = []
    for obs in observations {
        let container = obs.document
        let titleText = container.title?.transcript.trimmingCharacters(in: .whitespacesAndNewlines)
        for para in container.paragraphs {
            let bb = para.boundingRegion.boundingBox     // normalised, origin bottom-left
            let lines = para.lines
            var heights: [CGFloat] = []
            var texts: [String] = []
            var lineBoxes: [[CGFloat]] = []
            for ln in lines {
                let lb: NormalizedRect = ln.boundingBox
                let lx0: CGFloat = lb.origin.x * w
                let ly0: CGFloat = (1 - lb.origin.y - lb.height) * h
                let lx1: CGFloat = (lb.origin.x + lb.width) * w
                heights.append(lb.height * h)
                texts.append(ln.topCandidates(1).first?.string ?? "")
                lineBoxes.append([lx0, ly0, lx1])
            }
            if texts.isEmpty { texts = [para.transcript] }
            let lh: CGFloat = heights.isEmpty ? bb.height * h : heights.reduce(0, +) / CGFloat(heights.count)
            let transcript = para.transcript.trimmingCharacters(in: .whitespacesAndNewlines)
            let isTitle: Bool = (titleText ?? "").isEmpty == false && titleText == transcript
            let x0: CGFloat = bb.origin.x * w
            let x1: CGFloat = (bb.origin.x + bb.width) * w
            let y0: CGFloat = (1 - bb.origin.y - bb.height) * h
            let y1: CGFloat = (1 - bb.origin.y) * h
            var item: [String: Any] = ["lines": texts, "lbox": lineBoxes, "lh": lh, "title": isTitle]
            item["x0"] = x0; item["x1"] = x1; item["y0"] = y0; item["y1"] = y1
            out.append(item)
        }
    }
    return out
}
#endif

// --- older systems: plain line recognition ------------------------------------------------
func readLines(_ cg: CGImage, _ w: CGFloat, _ h: CGFloat) -> [[String: Any]] {
    let req = VNRecognizeTextRequest()
    req.recognitionLevel = .accurate
    req.usesLanguageCorrection = true
    req.recognitionLanguages = langs
    if #available(macOS 13.0, *) { req.automaticallyDetectsLanguage = false }
    try? VNImageRequestHandler(cgImage: cg, options: [:]).perform([req])
    var lines: [[String: Any]] = []
    for obs in req.results ?? [] {
        guard let cand = obs.topCandidates(1).first else { continue }
        let bb = obs.boundingBox
        lines.append(["t": cand.string, "x0": bb.minX * w, "x1": bb.maxX * w,
                      "y0": (1 - bb.maxY) * h, "y1": (1 - bb.minY) * h])
    }
    return lines
}

emit(["pages": doc.pageCount, "first": first, "last": last])
for i in (first - 1)..<last {
    guard let page = doc.page(at: i) else { continue }
    let (cgOpt, w, h) = autoreleasepool { render(page) }
    guard let cg = cgOpt else { emit(["page": i, "w": w, "h": h, "lines": []]); continue }
    #if compiler(>=6.2) && !PLAIN_OCR
    if #available(macOS 26.0, *), let paras = await readDocumentPage(cg, w, h) {
        emit(["page": i, "w": w, "h": h, "mode": "doc", "paras": paras])
        continue
    }
    #endif
    emit(["page": i, "w": w, "h": h, "lines": readLines(cg, w, h)])
}
