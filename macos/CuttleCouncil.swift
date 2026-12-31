import SwiftUI

struct Snapshot: Decodable, Sendable {
    struct Performance: Decodable, Sendable {
        struct Evidence: Decodable, Sendable {
            struct Period: Decodable, Sendable {
                let reviews, excluded, prs, repaired, calls, metered, timed, planned, high: Int
                let code, covered, repeats, repeat_calls, repeat_metered, repeat_repairs: Int
                let caught, missed, clean, false_alerts, passes: Int
                let median, p90, yield_rate, queue_p90, review_p90, ci_p90: Double?
                let queue_n, review_n, ci_n: Int
                let targeted, zero_hit, refocused: Int?
                let ci_fast, ci_seconds, partial, late_full, late_partial, line_hits, line_total: Int?

                var measuredShare: Double? {
                    code == 0 ? nil : Double(available) * 100 / Double(code)
                }
                var initial: String {
                    code == 0 ? "—" : "\(covered + (partial ?? 0))/\(code)"
                }
                var lateCount: String { code == 0 ? "—" : String(recovered) }
                var reviewTail: String { review_p90.map { String(format: "%.0fs", $0) } ?? "—" }
                var meanGrace: String {
                    guard let ci_seconds, timed > 0 else { return "—" }
                    return String(format: "%.1fs", Double(ci_seconds) / Double(timed))
                }

                var recovered: Int { (late_full ?? 0) + (late_partial ?? 0) }
                var available: Int { covered + (partial ?? 0) + recovered }
                let interval: [Double]?

                var fixes: String {
                    guard let rate = yield_rate else { return "—" }
                    return "\(Int((rate * 100).rounded()))%  \(repaired)/\(prs)"
                }
                var bounds: String {
                    guard let interval, interval.count == 2 else { return "—" }
                    return interval.map { "\(Int(($0 * 100).rounded()))%" }.joined(separator: "–")
                }
                var latency: String {
                    guard let median, let p90 else { return "—" }
                    return "\(Int(median.rounded()))s / \(Int(p90.rounded()))s"
                }
                var meanCalls: String {
                    guard metered > 0 else { return "—" }
                    return String(format: "%.1f", Double(calls) / Double(metered))
                }
            }
            struct Trial: Decodable, Sendable {
                let reviews, full, proposed, groups, lost, verified, lost_verified: Int
                let specialist_only, specialist_verified, paired, all_groups, all_verified: Int

                var summary: String {
                    if reviews == 0 { return "Waiting for the first new paired review." }
                    if lost_verified > 0 { return "Would lose verified fixes. Keep full reviews." }
                    if lost > 0 { return "Would lose findings. Keep full reviews." }
                    if proposed == full { return "No reductions proposed yet." }
                    return "Projection only. Full reviews continue."
                }
            }
            struct Rollout: Decodable, Sendable {
                let start, through: Int
                let repositories: [Repository]
            }
            let rollout, ci_rollout: Rollout?
            struct Repository: Decodable, Sendable {
                let trial: Trial?
                let repo, direction: String
                let current, previous: Period
                var verdict: String {
                    switch direction {
                    case "collecting": return current.reviews == 0
                        ? "Waiting for the first eligible review"
                        : "After deployment · collecting results"
                    case "higher": return "Higher verified fix rate"
                    case "lower": return "Lower verified fix rate"
                    case "inconclusive": return "No clear change in verified fix rate"
                    default: return "Too few PRs to compare fix rates"
                    }
                }
            }
            let end: Int
            let repositories: [Repository]
        }
        let evidence: Evidence?
        struct Timing: Decodable, Sendable {
            let median, p90: Double
            let n: Int
        }
        let turnaround: Timing?
        let verified_fixes, graded, audited: Int?
        struct Score: Decodable, Sendable {
            let model, role, precision, recall, latency: String
            let passes, graded, positives: Int
        }
        let jobs, planned, completed, skipped, cache_hits, failures: Int
        let scores: [Score]
    }
    struct Learning: Decodable, Sendable {
        struct Item: Decodable, Sendable, Identifiable {
            let id, kind, head, role, label: String
            let revision, number, chunk: Int
            let followup: Bool
            let suggestion: String?
            let automatic: Bool?
            var choices: [String] {
                kind == "finding" ? ["confirmed", "incorrect", "duplicate", "deferred", "unknown"]
                    : ["caught", "missed", "clean", "false-alert", "unknown"]
            }
            var validID: Bool {
                id.count == 64 && id.allSatisfy { "0123456789abcdef".contains($0) }
            }
        }
        struct JevDepth: Decodable, Sendable {
            let total, findings, clear: Int
        }
        struct Jev: Decodable, Sendable {
            let decisions: Int
            let fallbacks: [String: Int]
            let avg_risk_score: Double?
            let by_depth: [String: JevDepth]
        }
        let planner: String?
        struct Sample: Decodable, Sendable {
            struct Scores: Decodable, Sendable {
                let missed, false_alerts: Int
                let precision, recall, false_alert_rate: Double?
            }
            struct Council: Decodable, Sendable {
                let caught, missed, pending, rescued_passes, dropped_passes: Int
                let coverage: Double?
            }
            let council: Council?
            let fresh, cross_chunk, waiting: Bool?
            let batch: String
            let pending, missing, total: Int
            let items: [Item]
            let scores: Scores
        }
        struct Automatic: Decodable, Sendable {
            struct Period: Decodable, Sendable {
                let caught, missed, clean, false_alerts, retained, unscored: Int
                let recall, false_alert_rate: Double?
            }
            struct Last: Decodable, Sendable {
                let resolved, unresolved, retained, caught, missed: Int
            }
            let current, previous: Period
            struct Holdout: Decodable, Sendable {
                let families, clean, false_alerts, caught, missed, unscored: Int
                let repair_catches, peer_misses: Int
            }
            let holdout: Holdout?
            let last: Last?
        }
        let automatic: Automatic?
        let sample: Sample?
        let jev: Jev?
        let totals: [String: Int]
        let finding, audit, graded: [Item]
    }
    struct Forecasts: Decodable, Sendable {
        struct Result: Decodable, Sendable {
            let repo, status: String
            let routing: String?
            let reviews, folds, paired, specialist_verified, verified: Int
            let full, proposed, lost_verified, trials: Int
            let baseline, mae, baseline_p90, p90: Double?
            let per_100_calls, per_minute: Double?
            let costed: Int?
        }
        let updated: Int
        let repositories: [Result]
    }
    let forecasts: Forecasts?
    let performance: Performance?
    let learning: Learning?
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
        let acknowledge, waive: Bool?
        let number: Int?
    }
    struct Job: Decodable, Sendable {
        let updated: Int?
        let action: Intervention?
        let label, status, detail: String
        let url: URL
        let head, stage, provider, decision, acknowledgment: String?
        let position: Int?
        let forecast: String?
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
    let jobs, holds, blocked, history, overrides: [Job]?
    let deliveries, past_deliveries: [Job]?
    var needsAttention: Bool {
        !(holds ?? []).isEmpty || !(blocked ?? []).isEmpty || !(deliveries ?? []).isEmpty
    }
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
    let loginItem = LoginItem()
    @Published var snapshot: Snapshot?
    @Published var error = false
    @Published var incompatibleSnapshot = false
    @Published var busy = false
    @Published var notice: String?
    private let service = Supervisor()

    func applyOverrides(_ choices: [OwnerOverride]) async {
        guard !busy, !error, !choices.isEmpty else { return }
        busy = true
        var failed = [String]()
        for (index, item) in choices.enumerated() {
            notice = "Checking \(item.label) · \(index + 1) of \(choices.count)"
            do {
                let result = try await service.run(item.command, item.arguments)
                let reply = String(decoding: result, as: UTF8.self)
                let expected = item.command == "waive-hold" ? "Waived locally." : "Acknowledged locally."
                if !reply.hasPrefix(expected) { failed.append(item.label) }
            } catch {
                failed.append(item.label)
            }
        }
        let count = choices.count - failed.count
        notice = failed.isEmpty
            ? "Closed \(count) locally. Undo under Local overrides."
            : "Closed \(count) locally. Couldn’t verify \(failed.count) including \(failed[0]). Check remaining alerts."
        busy = false
        await update()
    }

    func acknowledge(_ action: Snapshot.Intervention, updated: Int, restore: Bool, waiver: Bool = false) async {
        guard !busy else { return }
        busy = true
        notice = restore ? "Restoring attention…" : "Checking the current revision…"
        do {
            let command = waiver
                ? (restore ? "restore-hold" : "waive-hold")
                : (restore ? "restore-attention" : "acknowledge")
            let data = try await service.run(command, [action.id, String(updated), "confirm"])
            notice = String(decoding: data, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
        } catch {
            notice = "Couldn’t update the alert. Refresh the queue and try again."
        }
        busy = false
        await update()
    }

    func changeSample(closing batch: String? = nil, mode: String = "start") async {
        guard !busy, !error else { return }
        busy = true
        do {
            let action = batch.map { ["close", $0] } ?? [mode, "12"]
            _ = try await service.run("evaluate", ["sample"] + action)
            notice = batch != nil ? "Sample archived. Grades preserved." :
                (mode == "cross-chunk" ? "Cross-chunk audit enabled." : "Random sample saved locally.")
        } catch {
            notice = mode == "fresh" ? "Couldn’t start a fresh audit. Check eligible PRs with evaluate sample available." : "Couldn’t change the audit sample. Check the local evaluation report."
        }
        busy = false
        await update()
    }

    func grade(_ item: Snapshot.Learning.Item, as label: String) async {
        guard !busy, !error, item.validID, item.choices.contains(label) else { return }
        busy = true
        do {
            _ = try await service.run("feedback", [
                "grade", item.id, label, String(item.revision), "confirm"
            ])
            notice = "Grade saved locally. No review was requested."
        } catch {
            notice = "Couldn’t save the grade. Check the latest decision and try again."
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

    func update(_ command: String? = nil, args: [String] = []) async {
        guard !busy else { return }
        busy = true
        defer { busy = false }
        do {
            if let command { _ = try await service.run(command, args) }
            let data = try await service.run("snapshot")
            snapshot = try JSONDecoder().decode(Snapshot.self, from: data)
            error = false
            incompatibleSnapshot = false
        } catch {
            incompatibleSnapshot = error is DecodingError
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
        if job.status == "delivery_failed" { return .orange }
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
                if let position = job.position {
                    Text("Projected queue position · \(position)").font(.caption).foregroundStyle(.secondary)
                }
                if let forecast = job.forecast {
                    Label(forecast, systemImage: "timer").font(.caption)
                        .multilineTextAlignment(.leading).fixedSize(horizontal: false, vertical: true)
                }
                if !compact && !job.detail.isEmpty {
                    Text(job.detail).font(.caption).foregroundStyle(.secondary)
                        .multilineTextAlignment(.leading).fixedSize(horizontal: false, vertical: true)
                }
                if !compact, let decision = job.decision {
                    Text("Plan · " + decision).font(.caption).foregroundStyle(.secondary)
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
                if !expanded, job.acknowledgment == "waived", action.waive == true {
                    Button("Undo override") {
                        Task { await model.acknowledge(action, updated: updated, restore: true, waiver: true) }
                    }.disabled(model.busy || model.error)
                }
                if !expanded, action.acknowledge == true, job.acknowledgment != "github" {
                    let restore = job.acknowledgment == "local"
                    Button(restore ? "Undo override" : "Acknowledge this revision") {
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
                    if action.waive == true, !confirming {
                        if job.acknowledgment == "waived" {
                            Button("Undo waiver") {
                                Task { await model.acknowledge(action, updated: updated, restore: true, waiver: true) }
                            }.disabled(model.busy || model.error)
                        } else {
                            Button("Waive review…") { confirming = true }
                                .disabled(model.busy || model.error)
                        }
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
                if confirming, action.waive == true {
                    Text("Waive \(job.label) at \(action.revision.prefix(8))? Only this local alert closes. The review stays withheld. No code is sent and no receipt is posted.")
                    HStack {
                        Button("Cancel") { confirming = false }
                        Button("Waive this revision") {
                            confirming = false
                            Task { await model.acknowledge(action, updated: updated, restore: false, waiver: true) }
                        }.disabled(model.busy || model.error)
                    }
                } else if confirming, action.retry {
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

struct OwnerOverride: Identifiable, Sendable {
    let action: Snapshot.Intervention
    let updated: Int
    let label, reason, command: String
    var id: String { "\(action.id):\(updated):\(command)" }
    var arguments: [String] { [action.id, String(updated), "confirm"] }

    init?(_ job: Snapshot.Job) {
        guard job.acknowledgment == nil, let action = job.action, let updated = job.updated,
              action.revision.count == 40, action.revision.allSatisfy({ "0123456789abcdef".contains($0) }),
              action.id.hasSuffix("-" + action.revision) else { return nil }
        switch job.status {
        case "security_hold" where action.waive == true:
            command = "waive-hold"
        case "incomplete", "interrupted":
            guard action.acknowledge == true else { return nil }
            command = "acknowledge"
        default:
            return nil
        }
        self.action = action
        self.updated = updated
        label = job.label
        reason = job.stage ?? job.status
    }
}

private struct OverridePanel: View {
    @EnvironmentObject var model: StateModel
    let jobs: [Snapshot.Job]
    @State private var selecting = false
    @State private var selected = Set<String>()
    @State private var confirming = false

    var body: some View {
        let eligible = jobs.compactMap(OwnerOverride.init)
        let ids = Set(eligible.map(\.id))
        let choices = eligible.filter { selected.contains($0.id) }
        if !eligible.isEmpty {
            VStack(alignment: .leading, spacing: 9) {
                HStack {
                    Label("Owner override", systemImage: "shield.lefthalf.filled")
                        .font(.subheadline.weight(.semibold))
                    Spacer()
                    if selecting {
                        Button("Cancel") { reset() }
                    } else {
                        Button("Choose holds…") { selecting = true }
                    }
                }
                if selecting {
                    if !confirming {
                        HStack {
                            Button(selected == ids ? "Clear selection" : "Select all") {
                                selected = selected == ids ? [] : ids
                            }
                            Spacer()
                            Text("\(choices.count) of \(eligible.count) selected").foregroundStyle(.secondary)
                        }
                    }
                    ForEach(confirming ? choices : eligible) { item in
                        let checked = Binding(get: { selected.contains(item.id) }, set: { on in
                            if on { selected.insert(item.id) } else { selected.remove(item.id) }
                        })
                        HStack(alignment: .top, spacing: 6) {
                            if confirming {
                                Image(systemName: "checkmark.circle.fill").foregroundStyle(.teal)
                            } else {
                                Toggle(item.label, isOn: checked).toggleStyle(.checkbox).labelsHidden()
                            }
                            VStack(alignment: .leading, spacing: 2) {
                                Text(verbatim: item.label).fontWeight(.semibold)
                                Text(verbatim: item.reason).foregroundStyle(.secondary)
                                Text(verbatim: String(item.action.revision.prefix(confirming ? 40 : 12)))
                                    .font(.caption2.monospaced()).textSelection(.enabled)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                        }
                        .accessibilityElement(children: .contain)
                    }
                    if eligible.count < jobs.count {
                        Text("Other alerts need individual inspection.").foregroundStyle(.secondary)
                    }
                    Text("Closes local alerts for these commits only. Reviews stay incomplete or withheld. No code is sent and no GitHub approval is posted.")
                        .fixedSize(horizontal: false, vertical: true)
                    HStack {
                        if confirming {
                            Button("Back") { confirming = false }
                            Spacer()
                            Button(choices.count == 1 ? "Confirm override" : "Confirm \(choices.count) overrides") {
                                reset()
                                Task { await model.applyOverrides(choices) }
                            }.buttonStyle(.borderedProminent).disabled(choices.isEmpty || choices.count != selected.count)
                        } else {
                            Button("Review selection…") { confirming = true }.disabled(choices.isEmpty)
                        }
                    }
                } else {
                    Text("Close one or more alerts locally for the current commits.")
                        .foregroundStyle(.secondary)
                }
            }
            .font(.caption).controlSize(.small).padding(10)
            .background(.orange.opacity(0.09), in: RoundedRectangle(cornerRadius: 10))
            .disabled(model.busy || model.error)
            .onChange(of: ids) { _, current in
                if !selected.isSubset(of: current) {
                    selected.formIntersection(current)
                    confirming = false
                }
            }
            .onDisappear { reset() }
        }
    }

    private func reset() {
        selecting = false
        confirming = false
        selected.removeAll()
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
    let loginItem: LoginItem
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
            LoginItemControl(item: loginItem)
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

/// A compact cross-repository view before the full per-repository ledger.
struct WorkstationView: View {
    let data: Snapshot
    @State private var metric = "speed"

    private func comparison(_ label: String, _ left: Double?, _ right: Double?, unit: String = "s") -> some View {
        let maximum = unit == "%" ? 100 : max(1, left ?? 0, right ?? 0)
        return VStack(alignment: .leading, spacing: 4) {
            Text(label).foregroundStyle(.secondary)
            ForEach(0..<2, id: \.self) { i in
                let value = i == 0 ? left : right
                let caption = metric == "estimate" ? (i == 0 ? "Baseline" : "Candidate") : (i == 0 ? "Before" : "After")
                HStack {
                    Text(caption).frame(width: 62, alignment: .leading)
                    GeometryReader { geo in
                        Capsule().fill(.secondary.opacity(0.12))
                        if let value {
                            Capsule().fill(i == 0 ? Color.secondary : Color.teal)
                                .frame(width: geo.size.width * (value / maximum))
                        }
                    }.frame(height: 7).accessibilityHidden(true)
                    Text(value.map { String(format: "%.1f", $0) + unit } ?? "—")
                        .frame(minWidth: 52, alignment: .trailing)
                }.accessibilityElement(children: .combine)
            }
        }
    }

    @ViewBuilder private func forecast(_ row: Snapshot.Forecasts.Result) -> some View {
        HStack {
            Text(row.repo).fontWeight(.semibold)
            Spacer()
            Text(row.status.capitalized).foregroundStyle(.secondary)
        }
        comparison("Mean absolute error · \(row.reviews) reviews · \(row.folds) days", row.baseline, row.mae)
        if let old = row.baseline_p90, let new = row.p90 {
            Text("P90 error  \(Int(old.rounded()))s → \(Int(new.rounded()))s")
        }
        if row.verified > 0 {
            Text("Specialists alone found \(row.specialist_verified)/\(row.verified) verified findings across \(row.paired) paired repeats.")
        }
        if let calls = row.per_100_calls, let minute = row.per_minute, let n = row.costed {
            Text(String(format: "%.1f verified per 100 calls · %.2f per review minute · %d paired reviews", calls, minute, n))
        }
        if let routing = row.routing {
            Text("Specialist reduction · " + (routing == "insufficient" ? "insufficient evidence" : routing))
                .foregroundStyle(.secondary)
        }
        if row.trials > 0 {
            Text("Shadow · \(row.trials) trials · \(row.full) → \(row.proposed) passes · \(row.lost_verified) verified findings at risk")
                .foregroundStyle(row.lost_verified > 0 ? Color.orange : .secondary)
        }
    }

    @ViewBuilder private func timing(_ repo: Snapshot.Performance.Evidence.Repository) -> some View {
        let a = repo.previous
        let b = repo.current
        HStack {
            Text(repo.repo).fontWeight(.semibold)
            Spacer()
            Text("\(a.reviews) → \(b.reviews) reviews").foregroundStyle(.secondary)
        }
        if metric == "speed" {
            comparison("Median turnaround", a.median, b.median)
            Text("CI mean  \(a.meanGrace) → \(b.meanGrace)   ·   Review p90  \(a.reviewTail) → \(b.reviewTail)")
        } else {
            comparison("Code reviews with line data", a.measuredShare, b.measuredShare, unit: "%")
            Text("At review  \(a.initial) → \(b.initial)   ·   Late  \(a.lateCount) → \(b.lateCount)")
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 9) {
            Label("Across repositories", systemImage: "rectangle.3.group").font(.headline)
            Picker("Metric", selection: $metric) {
                Text("Speed").tag("speed")
                Text("Coverage").tag("coverage")
                Text("Validation").tag("estimate")
            }.pickerStyle(.segmented).labelsHidden()
            if metric == "estimate" {
                if let study = data.forecasts {
                    Text("Review duration · offline replay · lower error is better. Routing stays unchanged.")
                        .foregroundStyle(.secondary)
                    ForEach(study.repositories, id: \.repo) { result in
                        Divider()
                        forecast(result)
                    }
                    Text("Updated \(Date(timeIntervalSince1970: Double(study.updated)).formatted(date: .abbreviated, time: .shortened))")
                        .foregroundStyle(.secondary)
                } else {
                    Text("Waiting for fresh validation results.")
                }
            } else if let change = data.performance?.evidence?.ci_rollout {
                Text("CI rollout · 72h before · \(min(72, (change.through - change.start) / 3600)) of 72h after")
                    .foregroundStyle(.secondary)
                ForEach(change.repositories, id: \.repo) { repo in
                    Divider()
                    timing(repo)
                }
                Text(metric == "speed" ? "Scales vary by repository. Review mix can change." :
                        "Includes partial line data. Late reports arrived after review.")
                    .foregroundStyle(.secondary)
            } else {
                Text("Waiting for CI rollout evidence.")
            }
        }
        .font(.caption).monospacedDigit().fixedSize(horizontal: false, vertical: true)
        .padding(12).background(.teal.opacity(0.07), in: RoundedRectangle(cornerRadius: 12))
    }
}

private struct EvidenceView: View {
    typealias Evidence = Snapshot.Performance.Evidence
    let evidence: Evidence
    @State private var selection = ""
    @State private var period = "ci"

    private var rollout: Evidence.Rollout? {
        if period == "trend" { return nil }
        return period == "ci" ? evidence.ci_rollout ?? evidence.rollout : evidence.rollout
    }

    private var showCI: Bool { period == "ci" && evidence.ci_rollout != nil }
    private var rows: [Evidence.Repository] { rollout?.repositories ?? evidence.repositories }

    private func trialView(_ t: Evidence.Trial) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Label("Held-out repeats · 14 days", systemImage: "scale.3d").fontWeight(.semibold)
            Text(t.summary).foregroundStyle(t.lost > 0 ? Color.orange : Color.secondary)
            if t.reviews > 0 {
                Text("\(t.reviews) reviews · \(t.full) actual passes → \(t.proposed) proposed")
                Text("Would lose \(count(t.lost, t.groups)) findings · \(count(t.lost_verified, t.verified)) verified fixes")
            }
            if t.paired > 0 {
                Text("Across \(t.paired) full repeats, specialists alone caught \(count(t.specialist_only, t.all_groups)) findings and \(count(t.specialist_verified, t.all_verified)) verified fixes.")
            }
        }
    }


    private func count(_ n: Int, _ d: Int) -> String {
        d == 0 ? "—" : "\(n)/\(d)"
    }

    private func late(_ p: Evidence.Period) -> String {
        p.code == 0 ? "—" : "\(p.late_full ?? 0) / \(p.late_partial ?? 0)"
    }

    private func phase(_ seconds: Double?, _ n: Int) -> String {
        guard let seconds, n > 0 else { return "—" }
        return "\(Int(seconds.rounded()))s · \(n)"
    }

    private func row(_ name: String, _ before: String, _ after: String) -> some View {
        GridRow {
            Text(name).foregroundStyle(.secondary)
            Text(before)
            Text(after).fontWeight(.medium)
        }.accessibilityElement(children: .combine)
    }

    var body: some View {
        if let repo = rows.first(where: { $0.repo == selection }) ?? rows.first {
            let a = repo.previous
            let b = repo.current
            let end = Date(timeIntervalSince1970: TimeInterval(evidence.end))
            VStack(alignment: .leading, spacing: 7) {
                HStack {
                    Label("Review evidence", systemImage: "chart.bar.xaxis").font(.headline)
                    Spacer()
                    Picker("Repository", selection: Binding(
                        get: { repo.repo }, set: { selection = $0 }
                    )) {
                        ForEach(rows, id: \.repo) { item in
                            Text(item.repo).tag(item.repo)
                        }
                    }.labelsHidden().frame(maxWidth: 174)
                }
                if evidence.rollout != nil || evidence.ci_rollout != nil {
                    Picker("Comparison", selection: Binding(
                        get: { period == "ci" && evidence.ci_rollout == nil ? "focus" : period },
                        set: { period = $0 }
                    )) {
                        if evidence.ci_rollout != nil { Text("CI & coverage").tag("ci") }
                        if evidence.rollout != nil { Text("Review focus").tag("focus") }
                        Text("Trend").tag("trend")
                    }.pickerStyle(.segmented).labelsHidden()
                }
                Text(repo.verdict).fontWeight(.semibold)
                if let rollout {
                    let start = Date(timeIntervalSince1970: TimeInterval(rollout.start))
                    let hours = min(72, (rollout.through - rollout.start) / 3600)
                    Text("Deployment \(start.formatted(date: .abbreviated, time: .shortened)) · 72h before, \(hours)/72h after. Allow 24h for fixes.")
                        .foregroundStyle(.secondary)
                    if let trial = repo.trial { trialView(trial) }
                } else {
                    Text("Two 72h periods ending \(end.formatted(date: .abbreviated, time: .shortened)). Allows 24h for verified repairs.")
                        .foregroundStyle(.secondary)
                }
                Divider()
                Grid(alignment: .trailing, horizontalSpacing: 9, verticalSpacing: 5) {
                    GridRow {
                        Text("First review per PR").gridColumnAlignment(.leading)
                        Text(rollout == nil ? "Prior" : "Before")
                        Text(rollout == nil ? "Recent" : "After")
                    }.fontWeight(.semibold)
                    row("PRs with verified fixes", a.fixes, b.fixes)
                    row("95% interval", a.bounds, b.bounds)
                    Divider()
                    row("Complete reviews", "\(a.reviews)", "\(b.reviews)")
                    row("Median / p90", a.latency, b.latency)
                    row("Reviews timed", count(a.timed, a.reviews), count(b.timed, b.reviews))
                    row("Queue p90 · n", phase(a.queue_p90, a.queue_n), phase(b.queue_p90, b.queue_n))
                    if showCI {
                        row("CI wait / review", a.meanGrace, b.meanGrace)
                        row("Waited for CI", count(a.ci_n, a.timed), count(b.ci_n, b.timed))
                        row("Skipped extra poll", "—", count(b.ci_fast ?? 0, b.reviews))
                    }
                    row("CI wait p90 · n", phase(a.ci_p90, a.ci_n), phase(b.ci_p90, b.ci_n))
                    row("Review p90 · n", phase(a.review_p90, a.review_n), phase(b.review_p90, b.review_n))
                    row("Calls per review", a.meanCalls, b.meanCalls)
                    row("Reviews metered", count(a.metered, a.reviews), count(b.metered, b.reviews))
                    row("Repeat calls / all", count(a.repeat_calls, a.calls), count(b.repeat_calls, b.calls))
                    row("Repeats with fixes", count(a.repeat_repairs, a.repeats), count(b.repeat_repairs, b.repeats))
                    row("High depth / planned", count(a.high, a.planned), count(b.high, b.planned))
                    if showCI {
                        Divider()
                        row("Full at review", count(a.covered, a.code), count(b.covered, b.code))
                        row("Partial at review", count(a.partial ?? 0, a.code), count(b.partial ?? 0, b.code))
                        row("Late · full / partial", late(a), late(b))
                        row("Any line data¹", count(a.available, a.code), count(b.available, b.code))
                        row("Lines hit / measured", count(a.line_hits ?? 0, a.line_total ?? 0),
                            count(b.line_hits ?? 0, b.line_total ?? 0))
                    } else {
                        row("Coverage known¹", count(a.covered, a.code), count(b.covered, b.code))
                    }
                    if rollout != nil && !showCI {
                        row("Test probes · reviews", "—", count(b.targeted ?? 0, b.reviews))
                        row("Zero-hit probes", "—", count(b.zero_hit ?? 0, b.targeted ?? 0))
                        row("Jev repeat focus", "—", count(b.refocused ?? 0, b.reviews))
                    }
                    Divider()
                    row("Caught / scored²", count(a.caught, a.caught + a.missed), count(b.caught, b.caught + b.missed))
                    row("False alerts / controls", count(a.false_alerts, a.false_alerts + a.clean), count(b.false_alerts, b.false_alerts + b.clean))
                }.monospacedDigit()
                if showCI {
                    Text("¹ Code reviews with any verified line data. Late reports in either column arrived after the original check. Unmeasured lines remain unknown. ² Passes on known defects.")
                } else {
                    Text("¹ Code reviews with measured patch coverage. ² Passes on known defects. Controls cover pin consistency only.")
                }
                Text("A verified fix needs a failing test that passed after repair. Rates depend on the changes reviewed and which fixes were recorded.")
                if a.excluded + b.excluded > 0 {
                    Text("\(a.excluded + b.excluded) reviews excluded without eligible passes.")
                }
            }
            .font(.caption).fixedSize(horizontal: false, vertical: true)
            .padding(10).background(.teal.opacity(0.08), in: RoundedRectangle(cornerRadius: 10))
        }
    }
}

private struct PerformanceView: View {
    let data: Snapshot.Performance

    private func metric(_ title: String, _ value: Int) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(String(value)).font(.title2.weight(.semibold)).monospacedDigit()
            Text(title).font(.caption).foregroundStyle(.secondary)
        }.frame(maxWidth: .infinity, alignment: .leading)
            .accessibilityElement(children: .combine)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 5) {
            Text("Recent performance · \(data.jobs) jobs").font(.headline)
            if let timing = data.turnaround {
                Label(
                    "Median \(Int(timing.median.rounded()))s · p90 \(Int(timing.p90.rounded()))s · \(timing.n) deliveries",
                    systemImage: "clock"
                ).monospacedDigit()
            }
            if data.planned > 0 {
                Capsule().fill(.secondary.opacity(0.15))
                    .overlay(alignment: .leading) {
                        GeometryReader { geometry in
                            let fraction = min(1, max(0, Double(data.completed) / Double(data.planned)))
                            Capsule().fill(.teal).frame(width: geometry.size.width * fraction)
                        }
                    }
                    .frame(height: 6).padding(.vertical, 3).accessibilityHidden(true)
                Text("\(data.completed) of \(data.planned) passes · \(data.skipped) skipped · \(data.cache_hits) cached")
                    .monospacedDigit()
            }
            if data.failures > 0 {
                Text("Incomplete or interrupted · \(data.failures)").foregroundStyle(.secondary)
            }
            if let fixes = data.verified_fixes, let graded = data.graded, let audited = data.audited {
                HStack(spacing: 10) {
                    metric("Graded findings", graded)
                    Divider()
                    metric("Reproduced", fixes)
                    Divider()
                    metric("Pass audits", audited)
                }.fixedSize(horizontal: false, vertical: true)
                    .padding(10)
                    .background(.teal.opacity(0.10), in: RoundedRectangle(cornerRadius: 10))
            }
        }.font(.caption)
        if data.scores.isEmpty {
            Label("No attributed passes yet", systemImage: "chart.bar")
            Text("New reviews record each model and role. Older receipts have no individual grades.")
                .font(.caption).foregroundStyle(.secondary)
        } else {
            Text("Verified repairs favor positive results. Automatic audits cover verified repairs and pin consistency. See Routing → Sample for counts. Ranges show 95% intervals.")
                .font(.caption).foregroundStyle(.secondary)
            ForEach(Array(data.scores.enumerated()), id: \.offset) { _, row in
                VStack(alignment: .leading, spacing: 5) {
                    Text(row.model).fontWeight(.semibold)
                    HStack {
                        Text(row.role.capitalized).foregroundStyle(.teal)
                        Spacer()
                        Text("\(row.passes) passes · p90 \(row.latency)")
                    }
                    Divider()
                    HStack {
                        Text("Precision · \(row.graded) graded")
                        Spacer()
                        Text(row.precision).fontWeight(.medium)
                    }
                    HStack {
                        Text("Recall · \(row.positives) defects")
                        Spacer()
                        Text(row.recall).fontWeight(.medium)
                    }
                }
                .font(.caption).monospacedDigit()
                .padding(10).frame(maxWidth: .infinity, alignment: .leading)
                .background(.primary.opacity(0.055), in: RoundedRectangle(cornerRadius: 10))
            }
        }
    }
}

private struct GradeCard: View {
    @EnvironmentObject var model: StateModel
    let item: Snapshot.Learning.Item
    @State private var proposal: String?
    @State private var copied: String?

    private func copyCommand(_ title: String, _ command: String) -> some View {
        Button(copied == command ? "Copied" : title) {
            NSPasteboard.general.clearContents()
            if NSPasteboard.general.setString("~/.local/bin/cuttlecouncil feedback \(command) \(item.id)", forType: .string) {
                copied = command
            }
        }.disabled(!item.validID)
    }

    private func title(_ value: String) -> String {
        switch value {
        case "deferred": "Valid but deferred"
        case "unknown": "Unsure"
        case "false-alert": "False alert"
        default: value.capitalized
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            HStack {
                Text("PR #\(String(item.number)) · \(item.head)").fontWeight(.semibold)
                Spacer()
                Text("\(item.kind.capitalized) \(item.id.prefix(8))").monospaced()
            }
            Text("\(item.role.capitalized) · chunk \(item.chunk)" + (item.followup ? " · later revision reviewed" : ""))
                .foregroundStyle(.secondary)
            if item.automatic == true {
                Text("Automatic · \(title(item.label))")
            } else if item.revision > 0 {
                Text("Saved · \(title(item.label))")
            } else if let suggestion = item.suggestion {
                Text("Unverified suggestion · \(title(suggestion))").foregroundStyle(.orange)
            }
            if let proposal {
                Text("Save “\(title(proposal))” for this \(item.kind) on your Mac? This updates your local evaluation only.")
                    .fixedSize(horizontal: false, vertical: true)
                HStack {
                    Button("Cancel") { self.proposal = nil }
                    Button("Save grade") {
                        self.proposal = nil
                        Task { await model.grade(item, as: proposal) }
                    }.disabled(model.error || model.busy)
                }
            } else {
                HStack {
                    copyCommand("Copy scope", "context")
                    if item.kind == "finding" {
                        copyCommand("Copy claim", "inspect")
                    } else {
                        copyCommand("Copy reveal", "reveal")
                    }
                    Spacer()
                    Menu(item.revision > 0 || item.automatic == true ? "Revise…" : "Grade…") {
                        ForEach(item.choices, id: \.self) { value in
                            Button(title(value)) { proposal = value }
                        }
                    }.fixedSize().disabled(!item.validID || model.error || model.busy)
                }
            }
        }
        .controlSize(.small).font(.caption)
        .padding(10).frame(maxWidth: .infinity, alignment: .leading)
        .background(.primary.opacity(0.055), in: RoundedRectangle(cornerRadius: 10))
        .onDisappear { proposal = nil; copied = nil }
    }
}

private struct LearningView: View {
    @EnvironmentObject var model: StateModel
    let data: Snapshot.Learning
    @State private var section = "sample"
    @State private var closing: String?

    private func rate(_ title: String, _ value: Double?) -> some View {
        VStack(alignment: .leading) {
            Text(title).foregroundStyle(.secondary)
            Text(value?.formatted(.percent.precision(.fractionLength(0))) ?? "—")
                .font(.headline).monospacedDigit()
        }.frame(maxWidth: .infinity, alignment: .leading)
    }

    private func period(_ title: String, _ row: Snapshot.Learning.Automatic.Period) -> some View {
        let positives = row.caught + row.missed
        let controls = row.clean + row.false_alerts
        return HStack {
            Text(title).fontWeight(.medium).frame(width: 75, alignment: .leading)
            rate("Caught \(row.caught)/\(positives)", row.recall)
            rate("False alerts \(row.false_alerts)/\(controls)", row.false_alert_rate)
        }
    }

    @ViewBuilder private var samplePanel: some View {
        if let trend = data.automatic {
            VStack(alignment: .leading, spacing: 6) {
                Label("Automatic pass audits", systemImage: "chart.line.uptrend.xyaxis")
                    .fontWeight(.semibold)
                period("Last 7 days", trend.current)
                period("Prior 7 days", trend.previous)
                Text("Catches use verified repairs. False alerts cover pin consistency only. \(trend.current.unscored) passes unscored this week.")
                    .foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                if let h = trend.holdout {
                    Divider()
                    Text("Independent controls · \(h.families - h.unscored) of \(h.families) PRs scored")
                        .fontWeight(.semibold)
                    Text("Pin and JSON checks · \(h.clean) clean · \(h.false_alerts) false alerts · \(h.caught) caught · \(h.missed) missed")
                        .fixedSize(horizontal: false, vertical: true)
                    Text("Separate repair evidence · \(h.repair_catches) pass catches · \(h.peer_misses) silent misses")
                        .foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                }
                if let last = trend.last {
                    Text("Last sample · \(last.resolved) resolved · \(last.unresolved) open at close")
                    Text("\(last.caught) caught · \(last.missed) missed · \(last.retained) defects in final reports")
                }
            }.monospacedDigit().padding(9)
                .background(.teal.opacity(0.10), in: RoundedRectangle(cornerRadius: 10))
        }
        if let sample = data.sample {
            if sample.waiting == true {
                Label("Waiting for cross-chunk reviews", systemImage: "clock")
                    .fontWeight(.semibold)
                Text("CC will draw a new sample when eligible passes arrive.")
                    .fixedSize(horizontal: false, vertical: true)
            } else {
                let done = sample.total - sample.pending - sample.missing
                HStack {
                    Label(sample.cross_chunk == true ? "Cross-chunk audit" :
                        (sample.fresh == true ? "Fresh PR audit" : "Random audit"), systemImage: "shuffle").fontWeight(.semibold)
                    Spacer()
                    Text("\(done) of \(sample.total) resolved").monospacedDigit()
                }
                ProgressView(value: Double(done), total: Double(sample.total)).tint(.teal)
                HStack {
                    rate("Precision", sample.scores.precision)
                    rate("Pass recall", sample.scores.recall)
                    rate("False alerts", sample.scores.false_alert_rate)
                }.padding(9).background(.teal.opacity(0.10), in: RoundedRectangle(cornerRadius: 10))
                Text("\(sample.scores.missed) missed · \(sample.scores.false_alerts) false alerts · \(sample.missing) unavailable")
                if let council = sample.council {
                    VStack(alignment: .leading, spacing: 4) {
                        HStack {
                            Label("Council coverage", systemImage: "person.2")
                                .fontWeight(.semibold)
                            Spacer()
                            Text(council.coverage?.formatted(.percent.precision(.fractionLength(0))) ?? "—")
                                .font(.headline)
                        }
                        Text("\(council.caught) of \(council.caught + council.missed) known defects in final reports")
                        Text("\(council.rescued_passes) pass misses recovered · \(council.dropped_passes) catches lost")
                            .foregroundStyle(.secondary)
                        if council.pending > 0 {
                            Text("\(council.pending) passes await evidence or final matching.")
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }.monospacedDigit().padding(9)
                        .background(.secondary.opacity(0.08), in: RoundedRectangle(cornerRadius: 10))
                }
                if sample.pending > 0 {
                    Text("CC checks automatically and rotates after 48 hours. Unverified items stay unscored.")
                        .foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                }
            }
            if closing == sample.batch {
                HStack {
                    Button("Cancel") { closing = nil }
                    Button("Archive and keep grades") {
                        closing = nil
                        Task { await model.changeSample(closing: sample.batch) }
                    }.disabled(model.busy || model.error)
                }
            } else {
                Button("Archive sample…") { closing = sample.batch }
            }
        } else {
            Text("Randomly select up to 12 findings and 12 reviewer passes from the last 100 jobs. Silent passes are eligible. No model calls.")
                .fixedSize(horizontal: false, vertical: true)
            HStack {
                Button("Start random audit") { Task { await model.changeSample() } }
                Button("New PRs only") { Task { await model.changeSample(mode: "fresh") } }
                    .help("Only PR families first reviewed with the current review instructions")
            }.disabled(model.busy || model.error)
            Button("Sample cross-chunk reviews") { Task { await model.changeSample(mode: "cross-chunk") } }
                .help("Only passes that received context from another chunk. Waits automatically if none qualify.")
                .disabled(model.busy || model.error)
        }
    }

    var body: some View {
        let rows = section == "sample" ? data.sample?.items ?? [] :
            section == "finding" ? data.finding : section == "audit" ? data.audit : data.graded
        let isJev = data.planner == "jev"
        VStack(alignment: .leading, spacing: 7) {
            Label(
                isJev ? "Jev routing active" : "Heuristic routing",
                systemImage: isJev ? "bolt.circle" : "slider.horizontal.3"
            )
            .font(.headline)
            if isJev, let jev = data.jev {
                let fallbacks = jev.fallbacks.values.reduce(0, +)
                let avg = jev.avg_risk_score.map { String(format: "%.2f", $0) } ?? "—"
                let high = jev.by_depth["high"]
                let med = jev.by_depth["medium"]
                let low = jev.by_depth["low"]
                Text("\(jev.decisions) decisions · \(fallbacks) fallbacks · avg risk \(avg)")
                    .monospacedDigit()
                Text("Decisions by depth · High \(high?.total ?? 0) · Medium \(med?.total ?? 0) · Low \(low?.total ?? 0)")
                    .foregroundStyle(.secondary).monospacedDigit()
                Text("With findings · High \(high?.findings ?? 0) · Medium \(med?.findings ?? 0) · Low \(low?.findings ?? 0)")
                    .foregroundStyle(.secondary).monospacedDigit()
            } else {
                Text("Enable \"planner\": \"jev\" in settings.json to route with TypeSafe Jev.")
                    .foregroundStyle(.secondary)
            }
            Picker("Evidence", selection: $section) {
                Text("Sample").tag("sample")
                Text("Findings").tag("finding")
                Text("Audits").tag("audit")
                Text("Graded").tag("graded")
            }.pickerStyle(.segmented).labelsHidden()
            if section == "sample" {
                samplePanel
            } else {
                Text("Showing \(rows.count) of \(data.totals[section] ?? 0) · last 100 jobs")
                    .foregroundStyle(.secondary).monospacedDigit()
            }
        }.font(.caption)
        if rows.isEmpty && section != "sample" {
            Label("No items in this section", systemImage: "tray").foregroundStyle(.secondary)
        }
        ForEach(rows) { item in
            GradeCard(item: item).id(item.id + "-" + String(item.revision))
        }
    }
}

struct Panel: View {
    @ObservedObject private var releases = ReleaseModel.shared
    @State private var about = false
    @ObservedObject var model: StateModel
    @AppStorage("councilTab") private var tab = UserDefaults.standard.bool(forKey: "showJobs") ? "jobs" : "overview"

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
                Label(model.incompatibleSnapshot
                      ? "Can’t read this snapshot. Relaunch the app and check that the runtime matches."
                      : "Service unavailable. Data may be stale. Refresh to retry.",
                      systemImage: "exclamationmark.triangle")
                    .font(.callout).foregroundStyle(.orange)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if model.snapshot == nil && model.error {
                Button("Quit") { NSApplication.shared.terminate(nil) }
            }
            if about {
                Divider()
                AboutPanel(loginItem: model.loginItem, releases: releases)
                Button("Back to reviews") { about = false }
            } else if let data = model.snapshot {
                let running = (data.jobs ?? []).filter(\.isRunning)
                let waiting = (data.jobs ?? []).filter { !$0.isRunning }
                let attention = (data.holds ?? []) + (data.blocked ?? [])
                let deliveries = data.deliveries ?? []
                Picker("View", selection: $tab) {
                    Text("Overview").tag("overview")
                    Text("Jobs (\(data.active + attention.count + deliveries.count))").tag("jobs")
                    Text("Performance").tag("performance")
                    Text("Routing").tag("learning")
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
                        if tab == "performance" {
                            WorkstationView(data: data)
                            if let stats = data.performance {
                                if let evidence = stats.evidence {
                                    EvidenceView(evidence: evidence)
                                }
                                PerformanceView(data: stats)
                            } else {
                                Text("Performance unavailable. Check the local runtime and grade history.")
                            }
                        } else if tab == "learning" {
                            if let learning = data.learning {
                                LearningView(data: learning)
                            } else {
                                Text("Routing unavailable. Check the local runtime and grade history.")
                            }
                        } else if tab == "jobs" {
                            if data.active == 0 && attention.isEmpty && deliveries.isEmpty {
                                Label("Queue empty", systemImage: "checkmark.circle").foregroundStyle(.secondary)
                            }
                            OverridePanel(jobs: attention)
                            JobGroup(title: "Needs attention", jobs: attention)
                            JobGroup(title: "Running", jobs: running)
                            JobGroup(title: "Pending", jobs: waiting)
                            JobGroup(title: "Unconfirmed deliveries · Last 24 hours", jobs: deliveries)
                            if let past = data.past_deliveries, !past.isEmpty {
                                DisclosureGroup("Older unconfirmed deliveries (\(past.count))") {
                                    JobGroup(title: "Delivery history", jobs: past)
                                }
                            }
                            if let overrides = data.overrides, !overrides.isEmpty {
                                DisclosureGroup("Local overrides (\(overrides.count))") {
                                    JobGroup(title: "Closed locally", jobs: overrides)
                                }
                            }
                            let history = data.history ?? data.recent
                            JobGroup(title: "Recent", jobs: history.filter {
                                data.overrides == nil || !["local", "waived"].contains($0.acknowledgment ?? "")
                            })
                        } else {
                            JobGroup(title: "Running", jobs: running, compact: true)
                            if !deliveries.isEmpty {
                                Button { tab = "jobs" } label: {
                                    Label("Unconfirmed deliveries · \(deliveries.count) in the last day",
                                          systemImage: "exclamationmark.triangle")
                                        .foregroundStyle(.orange)
                                }.buttonStyle(.plain)
                            }
                            if !waiting.isEmpty || !attention.isEmpty {
                                Button { tab = "jobs" } label: {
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
                    .id(tab)
                Divider()
                HStack {
                    Button(data.paused ? "Resume" : "Pause") {
                        Task { await model.update(data.paused ? "resume" : "pause") }
                    }
                    .disabled(model.busy)
                    Button("Refresh quotas") { Task { await model.update("quota", args: ["recheck"]) } }.disabled(model.busy)
                    Spacer()
                    Button("Quit") { NSApplication.shared.terminate(nil) }
                        .help("Quitting leaves the supervisor running")
                }
            }
        }.padding(15).frame(width: 424)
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
