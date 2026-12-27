import Foundation

/// Only IDs are staged. Each refresh and commit uses the latest entries, including frames.
public struct EntryOrder {
    public private(set) var ids: [String]

    public init(_ entries: [Entry]) {
        ids = entries.map(\.id)
    }

    public func applying(to entries: [Entry]) -> [Entry] {
        var remaining = Dictionary(grouping: entries, by: \.id)
        var result = ids.flatMap { remaining.removeValue(forKey: $0) ?? [] }
        result += entries.filter { remaining[$0.id] != nil }
        return result
    }

    /// Compare the moving edge to the next slot's midpoint. Using the two edges
    /// keeps insertion stable even when a wide button passes a narrow one.
    public mutating func move(_ id: String, span: ClosedRange<CGFloat>, centers: [CGFloat]) -> Bool {
        guard let start = ids.firstIndex(of: id), centers.count == ids.count else { return false }
        var target = start
        while target > 0 && span.lowerBound < centers[target - 1] { target -= 1 }
        if target == start {
            while target + 1 < ids.count && span.upperBound > centers[target + 1] { target += 1 }
        }
        guard target != start else { return false }
        ids.insert(ids.remove(at: start), at: target)
        return true
    }
}
