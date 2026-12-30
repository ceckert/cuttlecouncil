import XCTest
@testable import CuttleCouncil

final class DeliveryTests: XCTestCase {
    func testOnlyRecentUnconfirmedDeliveriesRaiseAttention() throws {
        let row = """
            {"label":"demo #7","status":"delivery_failed","detail":"2 attempts",
             "head":"aaaaaaaa","stage":"Delivery unconfirmed","url":"https://example.org"}
            """
        for key in ["deliveries", "past_deliveries", "legacy"] {
            let data = """
                {"status":"idle","subtitle":"","poll":"","quota_age":"","active":0,
                 "paused":false,"rows":[],"recent":[],"\(key)":[\(row)]}
                """
            let state = try JSONDecoder().decode(Snapshot.self, from: Data(data.utf8))
            XCTAssertEqual(state.needsAttention, key == "deliveries")
            XCTAssertEqual(state.active, 0)
            if key == "deliveries" {
                let delivery = try XCTUnwrap(state.deliveries?.first)
                XCTAssertNil(OwnerOverride(delivery))
                XCTAssertNil(delivery.action)
            }
        }
    }
}
