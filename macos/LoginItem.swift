import ServiceManagement
import SwiftUI

protocol LoginService {
    var status: SMAppService.Status { get }
    func register() throws
    func unregister() throws
}

extension SMAppService: LoginService {}

@MainActor
final class LoginItem: ObservableObject {
    @Published private(set) var status: SMAppService.Status?
    @Published private(set) var error: String?
    private let service: LoginService?

    static func isInstalled(_ url: URL) -> Bool {
        let home = FileManager.default.homeDirectoryForCurrentUser
        return [home.appendingPathComponent("Applications/CuttleCouncil.app"),
                URL(fileURLWithPath: "/Applications/CuttleCouncil.app")]
            .contains { $0.standardizedFileURL.path == url.standardizedFileURL.path }
    }

    convenience init() {
        let installed = Bundle.main.bundleIdentifier == "io.github.ceckert.cuttlecouncil"
            && Self.isInstalled(Bundle.main.bundleURL)
        self.init(service: installed ? SMAppService.mainApp : nil, defaults: .standard)
    }

    init(service: LoginService?, defaults: UserDefaults) {
        self.service = service
        guard let service else { return }
        status = service.status
        // macOS also reports notRegistered after removal in System Settings.
        // Apply the default once per user, never on every launch or update.
        let key = "didConfigureLoginItem"
        guard status != .notFound, !defaults.bool(forKey: key) else { return }
        defaults.set(true, forKey: key)
        if status == .notRegistered { setEnabled(true) }
    }

    func refresh() {
        let current = service?.status
        if status != current {
            status = current
            error = nil
        }
    }

    func setEnabled(_ enabled: Bool) {
        guard let service else { return }
        refresh()
        error = nil
        do {
            if enabled && status == .notRegistered {
                try service.register()
            } else if !enabled && (status == .enabled || status == .requiresApproval) {
                try service.unregister()
            }
        } catch {
            self.error = "Couldn’t change Open at Login. Check Login Items in System Settings."
        }
        status = service.status
    }
}

struct LoginItemControl: View {
    @ObservedObject var item: LoginItem

    var body: some View {
        VStack(alignment: .leading, spacing: 5) {
            if item.status == nil {
                Text("Install CuttleCouncil in Applications to open it at login.")
            } else if item.status == .requiresApproval {
                Text("Open at Login needs your approval in System Settings.")
                HStack {
                    Button("Open Login Items") { SMAppService.openSystemSettingsLoginItems() }
                    Button("Remove Login Item") { item.setEnabled(false) }
                }
            } else if item.status == .notFound {
                Text("macOS couldn’t find this login item. Check the installed app in Applications.")
            } else {
                Toggle("Open at Login", isOn: Binding(
                    get: { item.status == .enabled },
                    set: { item.setEnabled($0) }
                ))
                Text("Opens the menu bar app. The review timer runs separately.")
                    .foregroundStyle(.secondary)
            }
            if let error = item.error {
                Text(error).foregroundStyle(.orange)
            }
            if item.status != .requiresApproval && (item.error != nil || item.status == .notFound) {
                Button("Open Login Items") { SMAppService.openSystemSettingsLoginItems() }
            }
        }
        .fixedSize(horizontal: false, vertical: true)
        .onAppear { item.refresh() }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            item.refresh()
        }
    }
}
