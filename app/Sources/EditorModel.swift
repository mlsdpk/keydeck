import AppKit

struct PaletteEntry: Equatable {
    var name: String
    var hex: String

    static func parse(_ response: JSON) -> [PaletteEntry] {
        ((response["palette"] as? [Any]) ?? []).compactMap { item in
            guard let d = item as? JSON, let name = d.string("name"), let hex = d.string("hex") else { return nil }
            return PaletteEntry(name: name, hex: hex)
        }
    }
}

struct EditorState {
    var deck: String?
    var document: String?
    var id: String?
    var slide: Int?
    var body: String
    var size: Double
    var color: String
    var mode: String
    /// The `target` object from `selection`, passed back unchanged so `apply` finds the
    /// equation the editor was opened on (or, with `"new": true`, the document a new
    /// equation goes into). Nil means insert a new equation into the front document.
    var target: Any?
    var stale = false
    var duplicates = 0
    /// The version placed before the one on the slide ({body, size, color, mode, sha}).
    var previous: JSON?
    /// A note from keydeck about this equation, shown in the editor's footer.
    var message: String?

    init(selection s: JSON, palette p: JSON) {
        let defaults = (p["defaults"] as? JSON) ?? [:]
        let isEquation = s.string("kind") == "equation"
        deck = s.string("deck")
        document = s.string("document")
        id = isEquation ? s.string("id") : nil
        slide = s.int("slide")
        body = s.string("body") ?? ""
        size = s.double("size") ?? defaults.double("size") ?? 40
        color = s.string("color") ?? defaults.string("color") ?? ""
        mode = s.string("mode") ?? defaults.string("mode") ?? "display"
        target = s["target"] is JSON ? s["target"] : nil
        stale = (s["stale"] as? Bool) ?? false
        duplicates = s.int("duplicates") ?? 0
        previous = isEquation ? s["previous"] as? JSON : nil
        message = s.string("message")
    }

    var isNew: Bool { id == nil || ((target as? JSON)?["new"] as? Bool) == true }

    /// The editable fields, for undoing Revert to Previous as one step.
    struct Fields: Equatable {
        var body: String
        var size: Double
        var color: String
        var mode: String
    }

    var fields: Fields {
        get { Fields(body: body, size: size, color: color, mode: mode) }
        set { body = newValue.body; size = newValue.size; color = newValue.color; mode = newValue.mode }
    }

    /// Loads the previous version into the fields. False when there is none.
    mutating func loadPrevious() -> Bool {
        guard let p = previous, let b = p.string("body") else { return false }
        body = b
        if let v = p.double("size") { size = v }
        color = p.string("color") ?? color
        mode = p.string("mode") ?? mode
        return true
    }

    /// After apply reported that the equation is gone: the next Apply inserts the edit
    /// as a new equation into the same document.
    mutating func becomeNew() {
        var t: JSON = ["new": true]
        if let old = target as? JSON {
            t["doc_id"] = old["doc_id"] ?? NSNull()
            t["document"] = old["document"] ?? NSNull()
        }
        target = t
        id = nil
        previous = nil
    }

    /// What to tell the user when the selection cannot be edited: keydeck's reason when
    /// it gave one (an equation without a source, an equation inside a group).
    static func otherMessage(_ s: JSON) -> String {
        if let m = s.string("message"), !m.isEmpty { return m }
        return "Select a single TeXKey equation to edit it, or select nothing to create a new equation."
    }

    /// The log line for a failed apply, with keydeck's detail when it sent one.
    static func applyErrorLog(_ resp: JSON) -> String {
        var line = "apply: error \(resp.errorMessage)"
        if let d = resp["detail"], !(d is NSNull),
           let data = try? JSONSerialization.data(withJSONObject: ["detail": d], options: [.sortedKeys]),
           let text = String(data: data, encoding: .utf8) {
            line += " " + text
        }
        return line
    }

    static func protocolError(selection s: JSON) -> String? {
        guard let kind = s.string("kind"), ["equation", "none", "other"].contains(kind) else {
            return "eq selection returned no valid \"kind\" (got \(String(describing: s["kind"])))."
        }
        if kind == "equation" {
            if !(s["target"] is JSON) { return "eq selection returned an equation without a \"target\" object. Update keydeck." }
            if s.string("id") == nil { return "eq selection returned an equation without an \"id\". Update keydeck." }
        }
        return nil
    }

    static func parseSize(_ text: String, formatter: NumberFormatter) -> Double? {
        guard let v = formatter.number(from: text.trimmingCharacters(in: .whitespaces))?.doubleValue, v > 0 else { return nil }
        return v
    }

    var previewArgs: JSON {
        var a: JSON = ["deck": deck ?? NSNull(), "body": body, "color": color, "mode": mode]
        a["size"] = size.rounded() == size ? NSNumber(value: Int(size)) : NSNumber(value: size)
        return a
    }

    var applyArgs: JSON {
        var a = previewArgs
        a["id"] = id ?? NSNull()
        a["target"] = target ?? "new"
        return a
    }
}

enum TextColorWrap {
    static func prefix(for color: String) -> String {
        if color.hasPrefix("#") {
            return "\\textcolor[HTML]{\(color.dropFirst().uppercased())}{"
        }
        return "\\textcolor{\(color)}{"
    }

    /// Ranges are UTF-16 offsets, as NSTextView uses. With an empty selection the result is an
    /// empty `\textcolor{...}{}` with the caret inside.
    static func wrap(text: String, selection: NSRange, color: String) -> (replacement: String, newSelection: NSRange) {
        let inner = selection.length > 0 ? (text as NSString).substring(with: selection) : ""
        let pre = prefix(for: color)
        let start = selection.location + (pre as NSString).length
        return (pre + inner + "}", NSRange(location: start, length: (inner as NSString).length))
    }

    static func apply(to textView: NSTextView, color: String) {
        let selection = textView.selectedRange()
        let r = wrap(text: textView.string, selection: selection, color: color)
        // shouldChangeText/didChangeText register the edit with the undo manager.
        guard textView.shouldChangeText(in: selection, replacementString: r.replacement) else { return }
        textView.textStorage?.replaceCharacters(in: selection, with: r.replacement)
        textView.didChangeText()
        textView.setSelectedRange(r.newSelection)
    }
}

enum PreviewScale {
    static let slideWidth = 1920.0

    /// Shows the equation at its real size on a 1920-pt slide fitted to `viewWidth`, enlarged
    /// when its text would be below `minEm` pixels per em and shrunk when it would overflow.
    /// `placedWidth` and `size` are in slide points, `pageWidth` is the PDF page width.
    static func compute(placedWidth: Double, size: Double, pageWidth: Double, viewWidth: Double,
                        minEm: Double = 14) -> (pdfScale: Double, slideScale: Double, enlarged: Bool, shrunk: Bool) {
        let slideScale = max(viewWidth, 1) / slideWidth
        var scale = slideScale
        var enlarged = false, shrunk = false
        if size > 0, size * scale < minEm {
            scale = minEm / size
            enlarged = true
        }
        let available = max(viewWidth - 16, 10)
        if placedWidth > 0, placedWidth * scale > available {
            scale = available / placedWidth
            shrunk = true
            enlarged = scale > slideScale + 1e-9
        }
        let pdfScale = pageWidth > 0 ? placedWidth * scale / pageWidth : scale * size / 10
        return (pdfScale, slideScale, enlarged, shrunk)
    }
}

enum HexColor {
    static func color(_ hex: String) -> NSColor? {
        var s = hex.trimmingCharacters(in: .whitespaces)
        if s.hasPrefix("#") { s.removeFirst() }
        guard s.count == 6, let v = UInt32(s, radix: 16) else { return nil }
        return NSColor(srgbRed: CGFloat((v >> 16) & 0xFF) / 255, green: CGFloat((v >> 8) & 0xFF) / 255,
                       blue: CGFloat(v & 0xFF) / 255, alpha: 1)
    }

    static func string(_ color: NSColor) -> String {
        let c = color.usingColorSpace(.sRGB) ?? color
        func byte(_ x: CGFloat) -> Int { max(0, min(255, Int((x * 255).rounded()))) }
        return String(format: "#%02X%02X%02X", byte(c.redComponent), byte(c.greenComponent), byte(c.blueComponent))
    }

    static func swatch(_ color: NSColor, size: CGFloat = 12) -> NSImage {
        NSImage(size: NSSize(width: size, height: size), flipped: false) { rect in
            let path = NSBezierPath(roundedRect: rect.insetBy(dx: 0.5, dy: 0.5), xRadius: 2.5, yRadius: 2.5)
            color.setFill()
            path.fill()
            NSColor.black.withAlphaComponent(0.35).setStroke()
            path.lineWidth = 1
            path.stroke()
            return true
        }
    }
}
