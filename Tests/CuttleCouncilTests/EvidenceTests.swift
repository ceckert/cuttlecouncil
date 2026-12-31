import XCTest
@testable import CuttleCouncil

final class EvidenceTests: XCTestCase {
    func testMissingEvidenceIsDistinctFromZeroVerifiedFixes() throws {
        let period = """
        {"reviews":3,"excluded":0,"prs":3,"repaired":0,"calls":6,"metered":3,
         "timed":0,"queue_n":0,"review_n":0,"ci_n":0,"planned":3,"high":2,"code":2,"covered":0,"repeats":0,
         "repeat_calls":0,"repeat_metered":0,"repeat_repairs":0,
         "caught":0,"missed":0,"clean":0,"false_alerts":0,"passes":6}
        """
        typealias Period = Snapshot.Performance.Evidence.Period
        let missing = try JSONDecoder().decode(Period.self, from: Data(period.utf8))
        XCTAssertEqual(missing.bounds, "—")
        XCTAssertEqual(missing.latency, "—")
        XCTAssertEqual(missing.meanCalls, "2.0")
        let zero = period.dropLast() + ",\"yield_rate\":0,\"interval\":[0,0.56]}"
        let measured = try JSONDecoder().decode(Period.self, from: Data(zero.utf8))
        XCTAssertEqual(measured.fixes, "0%  0/3")
        XCTAssertEqual(measured.bounds, "0%–56%")
    }
}
