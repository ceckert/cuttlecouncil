import XCTest
@testable import CuttleCouncil

final class OverrideTests: XCTestCase {
    func job(_ status: String, updated: Int = 1, waive: Bool = false, ack: Bool = false,
             closed: String? = nil, sha: String = String(repeating: "a", count: 40)) -> Snapshot.Job {
        let action = Snapshot.Intervention(id: "reef-1-" + sha, revision: sha, advice: "",
            handoff: "", retry: false, acknowledge: ack, waive: waive, number: 1)
        return Snapshot.Job(updated: updated, action: action, label: "reef #1", status: status,
            detail: "", url: URL(string: "https://example.org")!, head: String(sha.prefix(8)),
            stage: nil, provider: nil, decision: nil, acknowledgment: closed, position: nil, forecast: nil, age: nil,
            step: nil, total: nil, started: nil)
    }

    func testOnlyEligibleRows() {
        XCTAssertEqual(OwnerOverride(job("security_hold", waive: true))?.command, "waive-hold")
        XCTAssertEqual(OwnerOverride(job("incomplete", ack: true))?.command, "acknowledge")
        XCTAssertEqual(OwnerOverride(job("interrupted", ack: true))?.command, "acknowledge")
        XCTAssertNil(OwnerOverride(job("security_hold", ack: true)))
        XCTAssertNil(OwnerOverride(job("security_hold")))
        XCTAssertNil(OwnerOverride(job("posted", ack: true)))
        XCTAssertNil(OwnerOverride(job("incomplete", ack: true, closed: "local")))
        XCTAssertNil(OwnerOverride(job("security_hold", waive: true, closed: "waived")))
        XCTAssertNil(OwnerOverride(job("incomplete", ack: true, sha: "short")))
    }

    func testSelectionDoesNotCarryForward() throws {
        let first = try XCTUnwrap(OwnerOverride(job("incomplete", ack: true)))
        let refreshed = try XCTUnwrap(OwnerOverride(job("incomplete", updated: 2, ack: true)))
        let moved = try XCTUnwrap(OwnerOverride(job("incomplete", ack: true,
            sha: "aaaaaaaa" + String(repeating: "b", count: 32))))
        XCTAssertNotEqual(first.id, refreshed.id)
        XCTAssertNotEqual(first.id, moved.id)
        XCTAssertEqual(first.arguments, ["reef-1-" + String(repeating: "a", count: 40), "1", "confirm"])
    }
}
