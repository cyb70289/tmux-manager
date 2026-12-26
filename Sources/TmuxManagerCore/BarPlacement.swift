import Foundation

/// The bar's pinned corner: right and top edge, in Cocoa screen coordinates.
/// Rows grow left and columns grow down from this corner.
public struct BarAnchor: Codable, Equatable {
    public var right: Double
    public var top: Double

    public init(right: Double, top: Double) {
        self.right = right
        self.top = top
    }

    /// Anchor of an existing frame: its top-right corner.
    public init(topRightOf rect: ScreenRect) {
        self.init(right: rect.x + rect.w, top: rect.y + rect.h)
    }
}

public enum BarPlacement {
    /// Frame for a bar of `width` x `height` pinned at `anchor`.
    ///
    /// Slide only as far as needed to fit, without changing the saved anchor.
    public static func frame(width: Double,
                             height: Double,
                             anchor: BarAnchor,
                             visible: ScreenRect) -> ScreenRect {
        let x = max(visible.x, min(anchor.right, visible.x + visible.w) - width)
        let y = max(visible.y, min(anchor.top, visible.y + visible.h) - height)
        return ScreenRect(x: x, y: y, w: width, h: height)
    }
}
