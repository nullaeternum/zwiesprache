// Draws the Zwiesprache app icon (a gilded blackletter Z on dark crimson leather) into an .iconset.
// Usage: swift make_icon.swift <Cinzel.ttf> <out.iconset>
import AppKit
import CoreText

let args = CommandLine.arguments
let fontURL = URL(fileURLWithPath: args[1])
let outDir = URL(fileURLWithPath: args[2])
let fullBleed = args.count > 3 && args[3] == "ios"     // iPhone icons: square, iOS rounds the corners itself
try? FileManager.default.createDirectory(at: outDir, withIntermediateDirectories: true)
CTFontManagerRegisterFontsForURL(fontURL as CFURL, .process, nil)

func draw(_ px: Int) -> Data {
    let s = CGFloat(px)
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: px, pixelsHigh: px, bitsPerSample: 8,
                               samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
                               bytesPerRow: 0, bitsPerPixel: 0)!
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    let ctx = NSGraphicsContext.current!.cgContext
    let inset = fullBleed ? 0 : s * 0.098
    let body = NSRect(x: inset, y: inset, width: s - 2 * inset, height: s - 2 * inset)
    let radius = fullBleed ? 0 : body.width * 0.225
    let path = NSBezierPath(roundedRect: body, xRadius: radius, yRadius: radius)

    // shadow + leather
    ctx.saveGState()
    ctx.setShadow(offset: CGSize(width: 0, height: -s * 0.012), blur: s * 0.03, color: NSColor.black.withAlphaComponent(0.5).cgColor)
    NSColor(srgbRed: 0.10, green: 0.03, blue: 0.035, alpha: 1).setFill()
    path.fill()
    ctx.restoreGState()
    path.addClip()
    let leather = NSGradient(colors: [NSColor(srgbRed: 0.36, green: 0.07, blue: 0.09, alpha: 1),
                                      NSColor(srgbRed: 0.20, green: 0.04, blue: 0.05, alpha: 1),
                                      NSColor(srgbRed: 0.08, green: 0.02, blue: 0.025, alpha: 1)])!
    leather.draw(in: body, relativeCenterPosition: NSPoint(x: -0.25, y: 0.35))

    // candle glow
    let glow = NSGradient(colors: [NSColor(srgbRed: 1, green: 0.7, blue: 0.35, alpha: 0.22), NSColor.clear])!
    glow.draw(in: body.insetBy(dx: -s * 0.1, dy: -s * 0.1), relativeCenterPosition: NSPoint(x: 0, y: 0.15))

    // gilt double frame
    let gold = NSColor(srgbRed: 0.86, green: 0.69, blue: 0.38, alpha: 1)
    gold.withAlphaComponent(0.85).setStroke()
    let f1 = NSBezierPath(roundedRect: body.insetBy(dx: s * 0.05, dy: s * 0.05), xRadius: radius * 0.72, yRadius: radius * 0.72)
    f1.lineWidth = max(1, s * 0.008); f1.stroke()
    gold.withAlphaComponent(0.45).setStroke()
    let f2 = NSBezierPath(roundedRect: body.insetBy(dx: s * 0.075, dy: s * 0.075), xRadius: radius * 0.6, yRadius: radius * 0.6)
    f2.lineWidth = max(1, s * 0.004); f2.stroke()

    // the letter
    var font = NSFont(name: "Cinzel", size: s * 0.5) ?? NSFont(name: "Cinzel-Regular", size: s * 0.5) ?? NSFont.systemFont(ofSize: s * 0.5)
    let wght = NSFontDescriptor.AttributeName(rawValue: "NSCTFontVariationAttribute")
    let tag = 0x77676874   // 'wght'
    font = NSFont(descriptor: font.fontDescriptor.addingAttributes([wght: [tag: 700]]), size: s * 0.5) ?? font
    let para = NSMutableParagraphStyle(); para.alignment = .center
    let shadow = NSShadow(); shadow.shadowColor = NSColor.black.withAlphaComponent(0.55)
    shadow.shadowOffset = NSSize(width: 0, height: -s * 0.008); shadow.shadowBlurRadius = s * 0.015
    let attrs: [NSAttributedString.Key: Any] = [.font: font, .foregroundColor: gold, .paragraphStyle: para, .shadow: shadow]
    let z = NSAttributedString(string: "Z", attributes: attrs)
    let zs = z.size()
    z.draw(in: NSRect(x: 0, y: (s - zs.height) / 2 + s * 0.01, width: s, height: zs.height))

    // small crimson cross above and ornament below
    let small: [NSAttributedString.Key: Any] = [.font: NSFont.systemFont(ofSize: s * 0.07), .foregroundColor: gold.withAlphaComponent(0.8), .paragraphStyle: para]
    let orn = NSAttributedString(string: "✠", attributes: small)
    orn.draw(in: NSRect(x: 0, y: s * 0.74, width: s, height: s * 0.1))
    let orn2 = NSAttributedString(string: "❦", attributes: small)
    orn2.draw(in: NSRect(x: 0, y: s * 0.17, width: s, height: s * 0.1))

    NSGraphicsContext.restoreGraphicsState()
    return rep.representation(using: .png, properties: [:])!
}

if fullBleed {
    for px in [180, 192, 512] { try! draw(px).write(to: outDir.appendingPathComponent("icon-\(px).png")) }
    exit(0)
}
for (name, px) in [("16x16", 16), ("16x16@2x", 32), ("32x32", 32), ("32x32@2x", 64), ("128x128", 128),
                   ("128x128@2x", 256), ("256x256", 256), ("256x256@2x", 512), ("512x512", 512), ("512x512@2x", 1024)] {
    try! draw(px).write(to: outDir.appendingPathComponent("icon_\(name).png"))
}
