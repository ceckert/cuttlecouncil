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
    struct Intervention: Decodable, Sendable {
        let id, revision, advice, handoff: String
        let retry: Bool
        let acknowledge: Bool?
        let number: Int?
    }
    struct Job: Decodable, Sendable {
        let updated: Int?
        let action: Intervention?
        let label, status, detail: String
        let url: URL
        let head, stage, provider, acknowledgment: String?
        let age, step, total: Int?
        let started: Double?
        var identity: String { label + (head ?? "") }
        var isRunning: Bool { status == "running" }
        var isHeld: Bool { status == "security_hold" || status == "inspection_required" }
    }
    let status, subtitle, poll, quota_age: String
    let reserve: Double?
    let active: Int
    let paused: Bool
    let rows: [Row]
    let recent: [Job]
    let jobs, holds, blocked, history: [Job]?
    var needsAttention: Bool { !(holds ?? []).isEmpty || !(blocked ?? []).isEmpty }
}

actor Supervisor {
    func run(_ command: String, _ arguments: [String] = []) throws -> Data {
        let process = Process()
        process.executableURL = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".local/bin/cuttlecouncil")
        process.arguments = [command] + arguments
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
    @Published var notice: String?
    private let service = Supervisor()

    func acknowledge(_ action: Snapshot.Intervention, updated: Int, restore: Bool) async {
        guard !busy else { return }
        busy = true
        notice = restore ? "Restoring attention…" : "Checking the current revision…"
        do {
            let command = restore ? "restore-attention" : "acknowledge"
            let data = try await service.run(command, [action.id, String(updated), "confirm"])
            notice = String(decoding: data, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
        } catch {
            notice = "Couldn’t update the acknowledgment. Refresh the queue and try again."
        }
        busy = false
        await update()
    }

    func retry(_ action: Snapshot.Intervention, updated: Int) async {
        guard !busy else { notice = "Refresh in progress. Try again."; return }
        busy = true
        notice = "Checking the current head and receipts…"
        do {
            let result = try await service.run("retry-current", [action.id, String(updated), "confirm"])
            notice = String(decoding: result, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
        } catch {
            notice = "Could not verify retry. Refresh jobs before trying again."
        }
        busy = false
        await update()
    }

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

private struct JobCard: View {
    let job: Snapshot.Job
    var compact = false

    var tint: Color {
        if job.acknowledgment != nil { return .blue }
        if job.isHeld || job.status == "incomplete" || job.status == "interrupted" { return .orange }
        if job.isRunning { return .teal }
        if job.status == "clear" { return .green }
        return .secondary
    }

    func clock(_ seconds: Int) -> String {
        let s = max(0, seconds)
        return s >= 3600
            ? String(format: "%d:%02d:%02d", s / 3600, s / 60 % 60, s % 60)
            : String(format: "%d:%02d", s / 60, s % 60)
    }

    var body: some View {
        Link(destination: job.url) {
            VStack(alignment: .leading, spacing: 5) {
                HStack(spacing: 7) {
                    Image(systemName: job.isHeld ? "shield.lefthalf.filled" :
                          job.isRunning ? "waveform" : job.started != nil ? "clock" : "circle.fill")
                        .font(.caption).foregroundStyle(tint)
                    Text(job.label).fontWeight(.semibold).lineLimit(1)
                    Spacer(minLength: 4)
                    if let start = job.started {
                        TimelineView(.periodic(from: .now, by: 1)) { tick in
                            Text(clock(Int(tick.date.timeIntervalSince1970 - start)))
                                .monospacedDigit().foregroundStyle(.primary)
                        }.help("Time in this phase")
                    } else if let seconds = job.age {
                        Text(clock(seconds)).monospacedDigit().foregroundStyle(.secondary)
                            .help("Total elapsed time")
                    }
                    Image(systemName: "arrow.up.right").font(.caption2).foregroundStyle(.secondary)
                }
                HStack {
                    Text(job.stage ?? job.status).foregroundStyle(tint).fontWeight(.medium)
                    if compact, let provider = job.provider {
                        Text(provider.components(separatedBy: ":")[0]).foregroundStyle(.secondary)
                    }
                    Spacer()
                    if !compact, let head = job.head {
                        Text(head).monospaced().foregroundStyle(.secondary)
                    }
                    if compact, let step = job.step, let total = job.total {
                        Text("Pass \(step)/\(total)").monospacedDigit().foregroundStyle(.secondary)
                    }
                }.font(.caption)
                if !compact && !job.detail.isEmpty {
                    Text(job.detail).font(.caption).foregroundStyle(.secondary)
                        .multilineTextAlignment(.leading).fixedSize(horizontal: false, vertical: true)
                }
                if let step = job.step, let total = job.total, total > 1 {
                    HStack(spacing: 3) {
                        ForEach(1...total, id: \.self) { n in
                            Capsule().fill(Color.teal.opacity(n < step ? 1 : n == step ? 0.55 : 0.14))
                                .frame(height: 3)
                        }
                    }.accessibilityLabel("Pass \(step) of \(total)")
                }
            }.padding(10).frame(maxWidth: .infinity, alignment: .leading)
                .background(.primary.opacity(0.055), in: RoundedRectangle(cornerRadius: 10))
                .contentShape(Rectangle())
        }.buttonStyle(.plain).help("Open \(job.label) on GitHub")
    }
}

private struct InterventionTools: View {
    struct Inspection: Decodable {
        struct Security: Decodable {
            let paths: [String]?
            let path, rule: String?
            let input_line: Int?
        }
        let head, status: String
        let security: Security?
    }

    @EnvironmentObject var model: StateModel
    let job: Snapshot.Job
    let action: Snapshot.Intervention
    let updated: Int
    @State private var expanded = false
    @State private var preview = false
    @State private var confirming = false
    @State private var inspection = ""
    @State private var copied = false
    @State private var checking = false
    @State private var diagnosis = ""

    private func diagnose(_ number: Int) async {
        struct Result: Decodable {
            let action: String
            let reason, scan: String?
            let receipt, retry_option: Bool?
        }
        checking = true
        defer { checking = false }
        do {
            let data = try await Supervisor().run("diagnose", [String(number), action.revision])
            let result = try JSONDecoder().decode(Result.self, from: data)
            var lines = [result.scan, result.reason].compactMap { $0 }
            if let found = result.receipt {
                lines.append(found ? "Receipt found." : "No receipt on this commit.")
            }
            if result.retry_option == true { lines.append("Review the cause before retrying.") }
            diagnosis = lines.joined(separator: " ")
        } catch {
            diagnosis = "Couldn’t verify this revision. Refresh before acting."
        }
    }

    private func inspect() async {
        do {
            let data = try await Supervisor().run("inspect", [action.id])
            let item = try JSONDecoder().decode(Inspection.self, from: data)
            guard item.head == action.revision, item.status == job.status else {
                inspection = "Job changed. Refresh the queue."
                return
            }
            let metadata = item.security
            var lines = [String]()
            if let rule = metadata?.rule { lines.append("Rule · " + rule) }
            if let line = metadata?.input_line { lines.append("Scanner input line \(line)") }
            let paths = metadata?.paths ?? metadata?.path.map { [$0] } ?? []
            // Quote filenames as data. Never interpret them as links or shell input.
            for path in paths.prefix(5) { lines.append(String(reflecting: String(path.prefix(180)))) }
            if paths.count > 5 { lines.append("More paths in local inspection") }
            inspection = lines.isEmpty ? "No additional scanner metadata." : lines.joined(separator: "\n")
        } catch {
            inspection = "Unable to read local metadata."
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            HStack {
                Button(expanded ? "Hide" : job.status == "posted" ? "Fix findings…" : "Inspect") {
                    expanded.toggle()
                    if !expanded { confirming = false; preview = false; inspection = ""; diagnosis = ""; copied = false }
                }
                if !expanded, action.acknowledge == true, job.acknowledgment != "github" {
                    let restore = job.acknowledgment == "local"
                    Button(restore ? "Undo acknowledgment" : "Acknowledge this revision") {
                        Task { await model.acknowledge(action, updated: updated, restore: restore) }
                    }
                    .disabled(model.busy || model.error)
                    .help(restore ? "Show this revision in Needs attention again" :
                            "Dismiss this alert locally for this commit only. No approval, receipt or retry.")
                }
                if expanded {
                    Button(preview ? "Hide handoff" : "Agent handoff") { preview.toggle() }
                    if action.retry {
                        Button("Retry…") { confirming = true }
                            .disabled(model.busy || model.error || model.snapshot?.paused != false)
                    }
                }
            }
            if expanded {
                Text(action.advice)
                Text(action.revision).font(.caption2.monospaced()).textSelection(.enabled)
                if job.status != "posted", let number = action.number {
                    Button(checking ? "Checking…" : "Run read-only diagnosis") {
                        Task { await diagnose(number) }
                    }.disabled(checking)
                    if !diagnosis.isEmpty { Text(verbatim: diagnosis) }
                }
                if job.isHeld {
                    Button("Reveal local scanner details") { Task { await inspect() } }
                    if !inspection.isEmpty {
                        Text(verbatim: inspection).font(.caption.monospaced()).textSelection(.enabled)
                    }
                }
                if preview {
                    Text(verbatim: action.handoff).textSelection(.enabled)
                    if job.status == "posted" {
                        Text("Sending this asks the agent to read code, test fixes and push to the existing PR.")
                            .foregroundStyle(.orange)
                    }
                    Button(copied ? "Copied" : job.status == "posted" ? "Copy repair prompt" : "Copy diagnosis prompt") {
                        NSPasteboard.general.clearContents()
                        copied = NSPasteboard.general.setString(action.handoff, forType: .string)
                    }
                    Text("Paste in a trusted CLI. Sending it uses your account.").foregroundStyle(.secondary)
                }
                if confirming {
                    Text("Retry \(job.label) at \(action.revision.prefix(8)) once? A fresh review may use multiple subscription calls and post to GitHub.")
                    HStack {
                        Button("Cancel") { confirming = false }
                        Button("Queue once") {
                            confirming = false
                            Task { await model.retry(action, updated: updated) }
                        }.disabled(model.busy || model.error || model.snapshot?.paused != false)
                    }
                }
            }
        }
        .controlSize(.small).font(.caption).fixedSize(horizontal: false, vertical: true)
        .padding(.horizontal, 9)
        .onDisappear { expanded = false; preview = false; confirming = false; inspection = ""; diagnosis = ""; copied = false }
    }
}

private struct JobGroup: View {
    let title: String
    let jobs: [Snapshot.Job]
    var compact = false

    var body: some View {
        if !jobs.isEmpty {
            VStack(alignment: .leading, spacing: 7) {
                Text("\(title) · \(jobs.count)").font(.subheadline.weight(.semibold))
                    .foregroundStyle(.secondary)
                ForEach(jobs, id: \.identity) { job in
                    JobCard(job: job, compact: compact)
                    if let action = job.action, let updated = job.updated {
                        InterventionTools(job: job, action: action, updated: updated)
                            .id(action.id + String(updated))
                    }
                }
            }
        }
    }
}

private struct Quotas: View {
    let data: Snapshot
    var body: some View {
        VStack(alignment: .leading, spacing: 9) {
            Text(data.quota_age).font(.caption).foregroundStyle(.secondary)
            ForEach(Array(data.rows.enumerated()), id: \.offset) { index, row in
                VStack(alignment: .leading, spacing: 4) {
                    if index == 0 || data.rows[index - 1].label != row.label {
                        if index > 0 { Divider().padding(.bottom, 4) }
                        Text(row.label).fontWeight(.semibold)
                    }
                    HStack {
                        Text(row.window).foregroundStyle(.secondary)
                        Spacer()
                        if let value = row.remaining {
                            Text(value, format: .percent.precision(.fractionLength(0))).monospacedDigit()
                            Text("left")
                        }
                    }.font(.caption)
                    if let value = row.remaining {
                        ProgressView(value: value).tint(value <= (data.reserve ?? 0.1) ? .orange : .teal)
                    }
                    let note = [row.reason == "ready" ? "" : row.reason, row.hint]
                        .filter { !$0.isEmpty }.joined(separator: " · ")
                    if !note.isEmpty { Text(note).font(.caption).foregroundStyle(.secondary) }
                    if let health = row.health { ProviderHealth(health: health) }
                }
            }
        }
    }
}

@MainActor
final class ReleaseModel: ObservableObject {
    struct Release: Decodable {
        let tag, sha, installed: String
        let available: Bool
    }
    static let shared = ReleaseModel()
    static let home = URL(string: "https://github.com/ceckert/cuttlecouncil")!
    let version = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "dev"
    @Published var release: Release?
    @Published var status = ""
    @Published var busy = false
    private let service = Supervisor()

    func check() async {
        guard !busy else { return }
        busy = true
        defer { busy = false }
        release = nil
        status = "Checking the latest stable GitHub release…"
        do {
            let result = try await service.run("update-check")
            let item = try JSONDecoder().decode(Release.self, from: result)
            guard item.installed == version else {
                status = "App and supervisor versions differ. Follow the manual upgrade guide."
                return
            }
            status = item.available ? "Available · \(item.tag) · \(item.sha.prefix(12))" : "Up to date · \(version)"
            release = item
        } catch {
            status = "Couldn’t verify a release. Check GitHub CLI access or use the manual guide."
        }
    }

    func install(_ item: Release) async {
        guard !busy, item.available, item.sha == release?.sha else { return }
        let location = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Applications/CuttleCouncil.app")
        guard Bundle.main.bundleURL.resolvingSymlinksInPath().path == location.resolvingSymlinksInPath().path else {
            status = "Install the app in ~/Applications before updating."
            return
        }
        busy = true
        defer { busy = false }
        release = nil
        status = "Building and testing. Installation waits for the current review batch to finish."
        do {
            _ = try await service.run("update-install", [item.tag, item.sha, "confirm"])
        } catch {
            status = "Update did not complete. Check the installed version and upgrade guide."
            return
        }
        status = "Installed \(item.tag). Reopening…"
        let config = NSWorkspace.OpenConfiguration()
        config.createsNewApplicationInstance = true
        do {
            _ = try await NSWorkspace.shared.openApplication(at: location, configuration: config)
            NSApplication.shared.terminate(nil)
        } catch {
            status = "Installed \(item.tag). Quit and reopen the app to finish."
        }
    }
}

private struct AboutPanel: View {
    @ObservedObject var releases: ReleaseModel
    @State private var confirming = false

    var body: some View {
        VStack(alignment: .leading, spacing: 9) {
            Text("CuttleCouncil \(releases.version) · MIT").font(.headline)
            Text("Local GitHub review supervisor for your signed-in CLIs.")
            HStack {
                Link("Project", destination: ReleaseModel.home)
                Link("Field guide", destination: ReleaseModel.home.appendingPathComponent("blob/main/docs/field-guide.md"))
                Link("Help & upgrades", destination: ReleaseModel.home.appendingPathComponent("blob/main/docs/setup.md"))
                Link("Discussions", destination: ReleaseModel.home.appendingPathComponent("discussions"))
            }
            Link("Quota display inspired by Peter Steinberger’s CodexBar ↗",
                 destination: URL(string: "https://github.com/steipete/CodexBar")!)
            Divider()
            HStack {
                Button("Check for updates") {
                    confirming = false
                    Task { await releases.check() }
                }.disabled(releases.busy)
                if releases.busy { ProgressView().controlSize(.small) }
                Link("Release notes", destination: ReleaseModel.home.appendingPathComponent("releases/latest"))
            }
            Text(releases.status).fixedSize(horizontal: false, vertical: true)
            if let item = releases.release, item.available {
                if confirming {
                    Text("Trust this release? This runs source from GitHub, tests and rebuilds the supervisor and app, backs up the old version and restarts the app. Requires Swift tools.")
                        .fixedSize(horizontal: false, vertical: true)
                    Text(item.sha).font(.caption2.monospaced()).textSelection(.enabled)
                    HStack {
                        Button("Cancel") { confirming = false }
                        Button("Install \(item.tag) and reopen") {
                            confirming = false
                            Task { await releases.install(item) }
                        }
                    }
                } else {
                    Button("Review update…") { confirming = true }
                }
            }
        }.font(.caption).controlSize(.small).padding(.vertical, 4)
    }
}

struct Panel: View {
    @ObservedObject private var releases = ReleaseModel.shared
    @State private var about = false
    @ObservedObject var model: StateModel
    @AppStorage("showJobs") private var showJobs = false

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 9) {
                if let url = Bundle.main.url(forResource: "quill", withExtension: "png"),
                   let image = NSImage(contentsOf: url) {
                    Image(nsImage: image).resizable().scaledToFit().frame(width: 42, height: 42)
                }
                VStack(alignment: .leading, spacing: 2) {
                    Text("CuttleCouncil").font(.headline)
                    Text(model.snapshot?.subtitle ?? "Local PR supervisor")
                        .font(.caption).foregroundStyle(.secondary)
                }
                Spacer()
                Button { about.toggle() } label: {
                    Image(systemName: about ? "xmark.circle" : releases.busy ? "arrow.down.circle" : "info.circle")
                }.buttonStyle(.borderless).help("About, help and updates")
                    .accessibilityLabel("About, help and updates")
                if model.busy { ProgressView().controlSize(.small) }
                Button { Task { await model.update() } } label: {
                    Image(systemName: "arrow.clockwise")
                }.buttonStyle(.borderless).disabled(model.busy)
                    .accessibilityLabel("Refresh jobs").help("Refresh jobs now")
            }
            if let notice = model.notice {
                HStack {
                    Text(notice).font(.caption)
                    Spacer()
                    Button("Dismiss") { model.notice = nil }.controlSize(.small)
                }
            }
            if model.error {
                Text("Couldn’t read the service. Displayed data may be stale.").foregroundStyle(.orange)
            }
            if model.snapshot == nil && model.error {
                Button("Quit") { NSApplication.shared.terminate(nil) }
            }
            if about {
                Divider()
                AboutPanel(releases: releases)
                Button("Back to reviews") { about = false }
            } else if let data = model.snapshot {
                let running = (data.jobs ?? []).filter(\.isRunning)
                let waiting = (data.jobs ?? []).filter { !$0.isRunning }
                let attention = (data.holds ?? []) + (data.blocked ?? [])
                Picker("View", selection: $showJobs) {
                    Text("Overview").tag(false)
                    Text("Jobs (\(data.active + attention.count))").tag(true)
                }.pickerStyle(.segmented).labelsHidden()
                HStack(spacing: 6) {
                    Circle().fill(data.paused ? Color.orange :
                        ["idle", "busy"].contains(data.status) ? .teal : .red).frame(width: 7, height: 7)
                    if data.paused || !["idle", "busy"].contains(data.status) {
                        Text(data.status.capitalized)
                    }
                    Text("\(running.count) running · \(waiting.count) pending")
                        .fontWeight(.medium).monospacedDigit()
                    Spacer()
                    Text(data.poll).foregroundStyle(.secondary)
                }.font(.caption)
                Divider()
                ScrollView {
                    VStack(alignment: .leading, spacing: 14) {
                        if showJobs {
                            if data.active == 0 && attention.isEmpty {
                                Label("Queue empty", systemImage: "checkmark.circle").foregroundStyle(.secondary)
                            }
                            JobGroup(title: "Running", jobs: running)
                            JobGroup(title: "Pending", jobs: waiting)
                            JobGroup(title: "Needs attention", jobs: attention)
                            JobGroup(title: "Recent", jobs: data.history ?? data.recent)
                        } else {
                            JobGroup(title: "Running", jobs: running, compact: true)
                            if !waiting.isEmpty || !attention.isEmpty {
                                Button { showJobs = true } label: {
                                    HStack {
                                        if !waiting.isEmpty { Text("\(waiting.count) pending") }
                                        if !attention.isEmpty {
                                            Label("Needs attention · \(attention.count)", systemImage: "exclamationmark.circle")
                                                .foregroundStyle(.orange)
                                        }
                                        Spacer()
                                        Text("View jobs")
                                        Image(systemName: "chevron.right")
                                    }.font(.caption.weight(.medium)).contentShape(Rectangle())
                                }.buttonStyle(.plain)
                            }
                            Quotas(data: data)
                        }
                    }.frame(maxWidth: .infinity, alignment: .leading).padding(.vertical, 2)
                }.frame(height: min(410, (NSScreen.main?.visibleFrame.height ?? 800) - 234))
                    .id(showJobs)
                Divider()
                HStack {
                    Button(data.paused ? "Resume" : "Pause") {
                        Task { await model.update(data.paused ? "resume" : "pause") }
                    }
                    .disabled(model.busy)
                    Button("Refresh quotas") { Task { await model.update("quota") } }.disabled(model.busy)
                    Spacer()
                    Button("Quit") { NSApplication.shared.terminate(nil) }
                        .help("Quitting leaves the supervisor running")
                }
            }
        }.padding(15).frame(width: 398)
        .task {
            while !Task.isCancelled {
                await model.update()
                do { try await Task.sleep(for: .seconds(5)) } catch { break }
            }
        }
    }
}

@main
struct CuttleCouncil: App {
    @StateObject private var model = StateModel()
    var body: some Scene {
        MenuBarExtra {
            Panel(model: model).environmentObject(model)
        } label: {
            Image(systemName: model.error ? "exclamationmark.circle" :
                    model.snapshot?.paused == true ? "pause.circle" :
                    model.snapshot?.needsAttention == true ? "exclamationmark.bubble" : "eyes")
            if let count = model.snapshot?.active, count > 0 { Text("\(count)") }
        }.menuBarExtraStyle(.window)
    }
}
