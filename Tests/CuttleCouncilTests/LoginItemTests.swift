import ServiceManagement
import XCTest
@testable import CuttleCouncil

private final class FakeService: LoginService {
    var status: SMAppService.Status = .notRegistered
    var registrations = 0
    var removals = 0
    var fail = false

    func register() throws {
        registrations += 1
        if fail { throw CocoaError(.fileWriteNoPermission) }
        status = .enabled
    }

    func unregister() throws {
        removals += 1
        if fail { throw CocoaError(.fileWriteNoPermission) }
        status = .notRegistered
    }
}

final class LoginItemTests: XCTestCase {
    private func isolatedDefaults() -> UserDefaults {
        let suite = UUID().uuidString
        let defaults = UserDefaults(suiteName: suite)!
        addTeardownBlock { defaults.removePersistentDomain(forName: suite) }
        return defaults
    }

    @MainActor
    func testFirstLaunchAndOptOutSurviveUpdates() async {
        let defaults = isolatedDefaults()
        let service = FakeService()
        let item = LoginItem(service: service, defaults: defaults)
        XCTAssertEqual(item.status, .enabled)
        item.setEnabled(false)
        XCTAssertEqual(service.removals, 1)
        let next = LoginItem(service: service, defaults: defaults)
        XCTAssertEqual(next.status, .notRegistered)
        XCTAssertEqual(service.registrations, 1)
        next.setEnabled(true)
        XCTAssertEqual(next.status, .enabled)
        XCTAssertEqual(service.registrations, 2)
    }

    @MainActor
    func testExistingRegistrationAndSystemOptOutAreRespected() async {
        for state in [SMAppService.Status.enabled, .requiresApproval] {
            let defaults = isolatedDefaults()
            let service = FakeService()
            service.status = state
            let item = LoginItem(service: service, defaults: defaults)
            XCTAssertEqual(item.status, state)
            service.status = .notRegistered
            item.refresh()
            XCTAssertEqual(item.status, .notRegistered)
            _ = LoginItem(service: service, defaults: defaults)
            XCTAssertEqual(service.registrations, 0)
            XCTAssertEqual(service.removals, 0)
        }
    }

    @MainActor
    func testFailureShowsActualStateAndAllowsManualRetry() async {
        let service = FakeService()
        service.fail = true
        let item = LoginItem(service: service, defaults: isolatedDefaults())
        XCTAssertEqual(item.status, .notRegistered)
        XCTAssertNotNil(item.error)
        service.fail = false
        item.setEnabled(true)
        XCTAssertEqual(item.status, .enabled)
        XCTAssertNil(item.error)
        service.fail = true
        item.setEnabled(false)
        XCTAssertEqual(item.status, .enabled)
        XCTAssertNotNil(item.error)
    }

    @MainActor
    func testPendingApprovalCanBeRemovedWithoutRegisteringAgain() async {
        let service = FakeService()
        service.status = .requiresApproval
        let item = LoginItem(service: service, defaults: isolatedDefaults())
        item.setEnabled(true)
        XCTAssertEqual(service.registrations, 0)
        item.setEnabled(false)
        XCTAssertEqual(item.status, .notRegistered)
        XCTAssertEqual(service.removals, 1)
    }

    @MainActor
    func testBuildAndBackupDoNotConsumeFirstLaunch() async {
        let home = FileManager.default.homeDirectoryForCurrentUser
        let app = "CuttleCouncil.app"
        XCTAssertTrue(LoginItem.isInstalled(home.appendingPathComponent("Applications/" + app)))
        XCTAssertTrue(LoginItem.isInstalled(URL(fileURLWithPath: "/Applications/" + app)))
        for path in ["build/", ".local/share/pr-supervisor/backups/before-release/", "Downloads/"] {
            XCTAssertFalse(LoginItem.isInstalled(home.appendingPathComponent(path + app)))
        }
        let defaults = isolatedDefaults()
        XCTAssertNil(LoginItem(service: nil, defaults: defaults).status)
        let service = FakeService()
        _ = LoginItem(service: service, defaults: defaults)
        XCTAssertEqual(service.registrations, 1)
    }

    @MainActor
    func testMissingRecordRegistersOnceAndRespectsRemoval() async {
        let defaults = isolatedDefaults()
        let service = FakeService()
        service.status = .notFound
        let item = LoginItem(service: service, defaults: defaults)
        XCTAssertEqual(item.status, .enabled)
        XCTAssertEqual(service.registrations, 1)
        item.setEnabled(false)
        service.status = .notFound
        let reopened = LoginItem(service: service, defaults: defaults)
        XCTAssertEqual(reopened.status, .notFound)
        XCTAssertEqual(service.registrations, 1)
        reopened.setEnabled(true)
        XCTAssertEqual(reopened.status, .enabled)
        XCTAssertEqual(service.registrations, 2)
    }

    @MainActor
    func testMissingRecordFailureRequiresManualRetry() async {
        let defaults = isolatedDefaults()
        let service = FakeService()
        service.status = .notFound
        service.fail = true
        let item = LoginItem(service: service, defaults: defaults)
        XCTAssertNotNil(item.error)
        service.fail = false
        let reopened = LoginItem(service: service, defaults: defaults)
        XCTAssertEqual(service.registrations, 1)
        XCTAssertEqual(reopened.status, .notFound)
        reopened.setEnabled(true)
        XCTAssertEqual(reopened.status, .enabled)
        XCTAssertNil(reopened.error)
    }
}
