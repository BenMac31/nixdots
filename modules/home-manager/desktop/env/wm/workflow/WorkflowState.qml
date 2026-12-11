pragma Singleton
import QtQuick
import Quickshell
import Quickshell.Io

// The workday's live numbers, for the bar's instruments and the two desktop
// columns: daily KPIs and the After KPI gate, T3 Code threads waiting on Ben,
// outbound, the dose window, today's calendar and customer CI.
//
// workflow_feed.py does the reading. It prints one JSON snapshot a line
// whenever a source refreshes; each section carries `ok`, `error` and the
// `updatedAt` of its last good read, so a source that is down shows its age
// here and nothing waits on it. A section's data is only handed to the views
// when it has changed, so a poll that finds nothing new redraws nothing.
QtObject {
    id: root
    readonly property var names: ["kpi", "t3", "comms", "pk", "focus", "schedule", "ci"]
    property var kpi: ({})
    property var t3: ({})
    property var comms: ({})
    property var pk: ({})
    property var focus: ({})
    property var schedule: ({})
    property var ci: ({})
    // name -> {ok, known, error, updatedAt}, for every section.
    property var meta: ({})
    property string clock: ""
    property var seen: ({})
    property double receivedAt: 0
    // Moves every five seconds, so ages and the feed's own liveness are re-read.
    property double tick: Date.now()
    readonly property bool live: receivedAt > 0 && tick - receivedAt < 150000

    // The queue column's tab on show: tasks, t3 or schedule.
    property string tab: "tasks"
    readonly property var tabNames: ["tasks", "t3", "schedule"]
    readonly property string checkinUrl: "https://xiaserver.prairiedog-galaxy.ts.net/checkin"

    function take(line) {
        let next;
        try { next = JSON.parse(line); } catch (e) { return; }
        if (!next || typeof next !== "object") return;
        const status = {};
        const marks = Object.assign({}, seen);
        for (const name of names) {
            const section = next[name] || {};
            status[name] = {ok: section.ok === true, known: section.known === true, error: section.error || "", updatedAt: section.updatedAt || 0};
            // The stamps move on every poll; the data is what the views draw.
            const text = JSON.stringify(section, (key, value) => key === "updatedAt" || key === "checkedAt" ? undefined : value);
            if (marks[name] !== text) { marks[name] = text; root[name] = section; }
        }
        seen = marks;
        meta = status;
        clock = next.clock || "";
        receivedAt = Date.now();
        tick = receivedAt;
    }

    function known(name) { return meta[name] !== undefined && meta[name].known; }
    // A section whose last read failed, or all of them once the feed stops.
    function stale(name) { return !live || meta[name] === undefined || !meta[name].ok; }
    // "4m", "2h 05m": how long ago a section was last read well.
    function age(name) {
        const at = meta[name] ? meta[name].updatedAt : 0;
        return at > 0 ? span(Math.max(0, tick / 1000 - at) / 60) : "";
    }
    // What a section's heading says at its right: nothing while it is fresh.
    function note(name) {
        if (!stale(name)) return "";
        if (!known(name)) return !live && receivedAt === 0 ? "starting" : (meta[name] && meta[name].error) || "offline";
        return age(name) + " old";
    }
    // 54m, 1h 18m, 2d 4h.
    function span(minutes) {
        const m = Math.max(0, Math.round(minutes));
        if (m < 60) return m + "m";
        if (m < 2880) return Math.floor(m / 60) + "h " + String(m % 60).padStart(2, "0") + "m";
        return Math.floor(m / 1440) + "d " + Math.floor(m % 1440 / 60) + "h";
    }
    // The bar's form: 54m, 1h18m.
    function brief(minutes) {
        const m = Math.max(0, Math.round(minutes));
        return m < 60 ? m + "m" : Math.floor(m / 60) + "h" + String(m % 60).padStart(2, "0") + "m";
    }

    // The gate, as the KPI section and the queue both say it.
    readonly property var gate: kpi.gate || ({state: "locked"})
    readonly property string gateWords: gate.state === "override" ? "override until " + gate.until
        : gate.state === "unlocked" ? "gate unlocked" : "gate locked"
    readonly property color gateInk: gate.state === "override" ? Theme.warning : gate.state === "unlocked" ? Theme.bright : Theme.muted

    // The bar's instruments: a word, a value, its ink and its tip each.
    readonly property bool kpiShown: known("kpi")
    readonly property string kpiName: gate.state === "override" ? "override" : "kpi"
    readonly property string kpiValue: gate.state === "override" && gate.label ? gate.label : (kpi.done || 0) + "/" + (kpi.target || 0)
    readonly property color kpiInk: stale("kpi") ? Theme.muted : gate.state === "override" ? Theme.warning
        : gate.state === "unlocked" ? Theme.bright : Theme.text
    readonly property string kpiTip: "Daily KPIs " + (kpi.done || 0) + "/" + (kpi.target || 0) + ", " + (kpi.percent || 0) + "% of today. "
        + (gate.state === "override" ? "After KPI gate overridden until " + gate.until + " PT." : gate.state === "unlocked" ? "After KPI gate unlocked." : "After KPI gate locked.")
        + (stale("kpi") ? "\nLast read " + age("kpi") + " ago." : "") + "\nClick for the check-in."

    readonly property var next: schedule.next || null
    readonly property bool nextShown: known("schedule") && next !== null
    readonly property string nextValue: next === null ? "" : (next.inProgress ? "now" : brief(next.minutesUntil)) + " · " + next.title
    readonly property color nextInk: next !== null && next.urgent ? Theme.warning : Theme.text
    readonly property string nextTip: next === null ? "" : next.title + "\n" + next.start + " to " + next.end + " PT, " + next.durationMin + "m"
        + (next.inProgress ? ", " + brief(next.minutesLeft) + " left" : "") + "\nClick for Grail."

    readonly property bool t3Shown: known("t3")
    readonly property string t3Value: (t3.count || 0) + " wait"
    readonly property color t3Ink: stale("t3") ? Theme.muted : Theme.text
    readonly property string t3Tip: {
        const rows = (t3.actionable || []).slice(0, 5).map(r => (r["class"] ? r["class"] + "  " : "") + r.title);
        const held = (t3.deferredCount || 0) > 0
            ? "\n" + t3.deferredCount + " deferred" + (t3.deferredHidden ? " until KPIs are done" : ", shown while the gate is open") : "";
        return (t3.running || 0) + " running, " + (t3.actionableCount || 0) + " waiting on you" + held
            + (rows.length ? "\n" + rows.join("\n") : "") + "\nClick for T3 Code.";
    }

    readonly property bool pkShown: known("pk") && pk.active === true
    readonly property string pkValue: pk.phase === "trough" ? "trough" : brief(pk.minutesToCliff || 0)
    readonly property color pkInk: pk.phase === "trough" ? Theme.muted : pk.nearCliff ? Theme.warning : pk.phase === "peak" ? Theme.bright : Theme.text
    readonly property string pkTip: (pk.label || "") + ", " + (pk.phase || "")
        + (pk.phase === "trough" ? ", past the cliff at " + pk.cliffLabel + " PT" : ", cliff at " + pk.cliffLabel + " PT")

    readonly property bool ciShown: known("ci") && ci.healthy === false
    readonly property string ciValue: ci.pill || "alert"
    readonly property string ciTip: (ci.alerts || []).map(a => a.text + (a.customers && a.customers.length ? " (" + a.customers.join(", ") + ")" : "")).join("\n")
        + "\nClick for the CI inspector."

    function open(url) { if (url) Desktop.run(["xdg-open", url]); }
    // A waiting thread: its own link, or T3 Code itself when it has none.
    function openThread(url) { if (url) open(url); else focusT3(); }
    function openCheckin() { open(checkinUrl); }
    function openCi() { open(ci.web); }
    function openGrail() { Desktop.run(["grail"]); }
    // To the T3 Code window if there is one, else start it.
    function focusT3() {
        Desktop.run(["sh", "-c", "if hyprctl clients -j | grep -q '\"class\": \"com.t3tools.T3Code\"'; then "
            + "hyprctl dispatch 'hl.dsp.focus({ window = \"class:com.t3tools.T3Code\" })' | grep -qx ok "
            + "|| hyprctl dispatch focuswindow class:com.t3tools.T3Code; else exec t3code; fi"]);
    }
    // Read one source again now, or all of them.
    function refresh(section) {
        if (worker.running) worker.write(JSON.stringify({action: "refresh", section: section || ""}) + "\n");
    }

    // `qs ipc call workflow tab t3`, `... refresh`.
    property IpcHandler ipc: IpcHandler {
        target: "workflow"
        function tab(name: string): void { if (root.tabNames.includes(name)) root.tab = name; }
        function refresh(): void { root.refresh(""); }
    }
    property Process worker: Process {
        command: ["python3", Qt.resolvedUrl("workflow_feed.py").toString().replace("file://", "")]
        running: true
        stdinEnabled: true
        stdout: SplitParser { onRead: data => root.take(data) }
    }
    property Timer pulse: Timer {
        interval: 5000
        repeat: true
        running: true
        onTriggered: {
            root.tick = Date.now();
            if (!root.worker.running) root.worker.running = true;
        }
    }
}
