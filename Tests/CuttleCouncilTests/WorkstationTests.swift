import XCTest
@testable import CuttleCouncil

final class WorkstationTests: XCTestCase {
    func testProjectedOrderAndValidationDecode() throws {
        let raw = """
        {"status":"busy","subtitle":"","poll":"","quota_age":"","active":2,
         "paused":false,"rows":[],"recent":[],
         "jobs":[{"label":"demo #8","status":"running","detail":"","forecast":"Estimated review 48s","url":"https://example.org"},
                 {"label":"demo #7","status":"queued","detail":"","position":1,"url":"https://example.org"}],
         "forecasts":{"updated":111,"repositories":[{"repo":"demo","status":"insufficient",
              "reviews":0,"folds":0,"paired":2,"verified":0,"specialist_verified":0,
              "trials":0,"full":0,"proposed":0,"lost_verified":0}]}}
        """
        let data = try JSONDecoder().decode(Snapshot.self, from: Data(raw.utf8))
        XCTAssertEqual(data.jobs?.first?.forecast, "Estimated review 48s")
        XCTAssertNil(data.jobs?.first?.position)
        XCTAssertEqual(data.jobs?.last?.position, 1)
        let row = try XCTUnwrap(data.forecasts?.repositories.first)
        XCTAssertNil(row.mae)
        XCTAssertEqual(row.status, "insufficient")
    }
}
