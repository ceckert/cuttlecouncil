import SwiftUI

struct Snapshot: Decodable, Sendable {
    struct Health: Decodable, Sendable {
        let eligibility: String
        let blocked: Bool
        let summary, failure, stale: String?
    }
    struct Row: Decodable, Sendable {
        let health: Health?
        let label, window, reason, hint: String
        let remaining: Double?
    }
    struct Job: Decodable, Sendable {
        let label, status, detail: String
        let url: URL
    }
    let status, subtitle, poll, quota_age: String
    let reserve: Double?
    let active: Int
    let paused: Bool
    let rows: [Row]
    let recent: [Job]
}

actor Supervisor {
    func run(_ command: String) throws -> Data {
        let process = Process()
        process.executableURL = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".local/bin/cuttlecouncil")
        process.arguments = [command]
        let pipe = Pipe()
        process.standardOutput = pipe
        process.standardError = FileHandle.nullDevice
        try process.run()
        let result = pipe.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        guard process.terminationStatus == 0 else { throw CocoaError(.fileReadUnknown) }
        return result
    }
}

@MainActor
final class StateModel: ObservableObject {
    @Published var snapshot: Snapshot?
    @Published var error = false
    @Published var busy = false
    private let service = Supervisor()

    init() {
        Task {
            while !Task.isCancelled {
                await update()
                try? await Task.sleep(for: .seconds(30))
            }
        }
    }

    func update(_ command: String? = nil) async {
        guard !busy else { return }
        busy = true
        defer { busy = false }
        do {
            if let command { _ = try await service.run(command) }
            let data = try await service.run("snapshot")
            snapshot = try JSONDecoder().decode(Snapshot.self, from: data)
            error = false
        } catch {
            self.error = true
        }
    }
}

private struct ProviderHealth: View {
    let health: Snapshot.Health

    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            Label(health.eligibility, systemImage: health.blocked ? "clock" : "checkmark.circle")
                .foregroundStyle(health.blocked ? Color.orange : .secondary)
            if let summary = health.summary { Text(summary).monospacedDigit() }
            if let failure = health.failure { Text(failure) }
            if let stale = health.stale { Text(stale).italic() }
        }
        .font(.caption)
        .foregroundStyle(.secondary)
        .fixedSize(horizontal: false, vertical: true)
        .accessibilityElement(children: .combine)
    }
}

struct Panel: View {
    @ObservedObject var model: StateModel
    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                if let url = Bundle.main.url(forResource: "quill", withExtension: "png"),
                   let image = NSImage(contentsOf: url) {
                    Image(nsImage: image).resizable().scaledToFit().frame(width: 46, height: 46)
                }
                VStack(alignment: .leading) {
                    Text("CuttleCouncil").font(.headline)
                    Text(model.snapshot?.subtitle ?? "Local PR supervisor").font(.caption).foregroundStyle(.secondary)
                }
                Spacer()
                if model.busy { ProgressView().controlSize(.small) }
            }
            if model.error {
                Text("Couldn’t read the service. Check cuttlecouncil status in Terminal.")
                    .foregroundStyle(.orange)
            }
            if let data = model.snapshot {
                HStack {
                    Circle().fill(data.paused ? Color.orange : data.status == "idle" || data.status == "busy" ? .mint : .red).frame(width: 8)
                    Text("\(data.status.capitalized) · \(data.active) pending")
                    Spacer()
                    Text(data.poll).foregroundStyle(.secondary)
                }.font(.caption)
                Divider()
                Text(data.quota_age).font(.caption).foregroundStyle(.secondary)
                ScrollView {
                    VStack(alignment: .leading, spacing: 10) {
                        ForEach(Array(data.rows.enumerated()), id: \.offset) { index, row in
                            VStack(alignment: .leading, spacing: 3) {
                                HStack {
                                    if index == 0 || data.rows[index - 1].label != row.label {
                                        Text(row.label).fontWeight(.medium).lineLimit(2)
                                    }
                                    Text(row.window).foregroundStyle(.secondary)
                                    Spacer()
                                    if let value = row.remaining {
                                        Text(value, format: .percent.precision(.fractionLength(0))).monospacedDigit()
                                        Text("left")
                                    }
                                }
                                if let value = row.remaining {
                                    ProgressView(value: value).tint(value <= (data.reserve ?? 0.1) ? .orange : .teal)
                                }
                                let note = [row.reason == "ready" ? "" : row.reason, row.hint]
                                    .filter { !$0.isEmpty }.joined(separator: " · ")
                                if !note.isEmpty {
                                    Text(note).foregroundStyle(.secondary).font(.caption)
                                }
                                if let health = row.health {
                                    ProviderHealth(health: health)
                                }
                            }
                        }
                        Divider()
                        ForEach(Array(data.recent.enumerated()), id: \.offset) { _, job in
                            Link(destination: job.url) {
                                VStack(alignment: .leading) {
                                    HStack {
                                        Text(job.label).fontWeight(.medium)
                                        Spacer()
                                        Text(job.status)
                                        Image(systemName: "arrow.up.right")
                                    }
                                    if !job.detail.isEmpty {
                                        Text(job.detail).lineLimit(2).font(.caption).foregroundStyle(.secondary)
                                    }
                                }
                            }.buttonStyle(.plain)
                        }
                    }.frame(maxWidth: .infinity, alignment: .leading)
                }.frame(height: 420)
                Divider()
                HStack {
                    Button(data.paused ? "Resume" : "Pause") {
                        Task { await model.update(data.paused ? "resume" : "pause") }
                    }
                    Button("Refresh quotas") { Task { await model.update("quota") } }
                }.disabled(model.busy)
            }
            HStack {
                Text("Quitting leaves reviews running.").foregroundStyle(.secondary).font(.caption)
                Spacer()
                Button("Quit") { NSApplication.shared.terminate(nil) }
            }
        }.padding(16).frame(width: 360)
    }
}

@main
struct CuttleCouncil: App {
    @StateObject private var model = StateModel()
    var body: some Scene {
        MenuBarExtra {
            Panel(model: model)
        } label: {
            Image(systemName: model.error ? "exclamationmark.circle" :
                    model.snapshot?.paused == true ? "pause.circle" : "eyes")
            if let count = model.snapshot?.active, count > 0 { Text("\(count)") }
        }.menuBarExtraStyle(.window)
    }
}
