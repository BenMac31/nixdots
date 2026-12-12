pragma Singleton
import QtQuick
import Quickshell
import Quickshell.Io

QtObject {
    id: root
    property var todos: []
    property bool loading: false
    property bool busy: false
    property string filterFounder: "ben" // "ben" | "all" | "dan"
    property string statusMessage: ""
    property string error: ""
    signal created(var todo)

    readonly property string todoBin: "/home/greencheetah/.local/bin/todo"

    // Ben's open tasks whatever filter the panel is on, for the desktop
    // column's Tasks tab. Read with every refresh here (so a capture, a done
    // or a hand-off shows there at once) and once a minute besides.
    property var benTodos: []
    function refreshBen() {
        if (!benLoader.running) benLoader.running = true;
    }

    function refresh(syncFirst) {
        refreshBen();
        if (loader.running) return;
        root.loading = true;
        root.error = "";
        let args = [todoBin, "ls", "--json"];
        if (filterFounder === "blocked") {
            args.push("--all", "--blocked");
        } else if (filterFounder === "deferred") {
            args.push("--all", "--deferred");
        } else if (filterFounder === "delivered") {
            args.push("--delivered");
        } else if (filterFounder === "all") {
            args.push("--all");
        } else if (filterFounder === "dan") {
            args.push("--dan");
        } else {
            args.push("--ben");
        }
        loader.command = args;
        loader.running = true;
        if (syncFirst && !syncer.running) {
            syncer.command = [todoBin, "watch-tick", "--json"];
            syncer.running = true;
        }
    }

    function setFilter(founder) {
        if (filterFounder === founder) return;
        filterFounder = founder;
        refresh(false);
    }

    function addTask(rawText, notes, owner, prepMode, dueToken) {
        let text = (rawText || "").trim();
        if (!text || mutator.running) return;
        if (dueToken && text.indexOf(dueToken) < 0) {
            text = text + " " + dueToken;
        }
        root.busy = true;
        root.error = "";
        const isChain = text.indexOf(" -> ") >= 0 || text.toLowerCase().indexOf(" then: ") >= 0;
        root.statusMessage = isChain
            ? "Creating linked task chain..."
            : (owner === "dan"
                ? "Sending to Dan (xiaserver/checkin)..."
                : (prepMode === "none" ? "Saving task..." : "Creating task & spawning T3 Code prep session..."));

        let args = [todoBin, "add", "--json", "--quiet"];
        if (!isChain && owner === "dan" && text.toLowerCase().indexOf("@dan") < 0 && text.toLowerCase().indexOf("@ben") < 0) {
            args.push("--for", "dan");
        }
        if (prepMode === "draft" && text.toLowerCase().indexOf("@draft") < 0) {
            args.push("--draft");
        } else if (prepMode === "none" && text.toLowerCase().indexOf("@no-session") < 0) {
            args.push("--no-session");
        }
        const cleanNotes = (notes || "").trim();
        if (cleanNotes !== "") {
            args.push("--notes", cleanNotes);
        }
        args.push(text);
        mutator.actionKind = "add";
        mutator.command = args;
        mutator.running = true;
    }

    function markDone(todoId, opts) {
        if (!todoId || mutator.running) return;
        root.busy = true;
        root.error = "";
        const o = opts || {};
        const handoffTo = (o.handoffTo || "").trim();
        root.statusMessage = handoffTo
            ? ("Completing & handing off to @" + handoffTo + "...")
            : "Completing task...";
        let args = [todoBin, "done", "--json"];
        const pushLines = (flag, raw) => {
            const txt = (raw || "").trim();
            if (!txt) return;
            const lines = txt.split(/\r?\n/);
            for (let i = 0; i < lines.length; i++) {
                const s = lines[i].trim().replace(/^[-*]\s+/, "");
                if (s) args.push(flag, s);
            }
        };
        pushLines("--completed", o.completed);
        pushLines("--remaining", o.remaining);
        pushLines("--blocker", o.blockers);
        const docUrl = (o.docUrl || "").trim();
        if (docUrl) {
            args.push("--doc", docUrl);
        }
        const note = (o.note || "").trim();
        if (note) {
            args.push("--note", note);
        }
        if (handoffTo === "ben" || handoffTo === "dan") {
            args.push("--handoff", handoffTo);
        }
        args.push(todoId);
        mutator.actionKind = "done";
        mutator.command = args;
        mutator.running = true;
    }

    function openUrl(url) {
        if (!url) return;
        Desktop.run(["xdg-open", url]);
        Desktop.closeLauncher();
    }

    function assignDan(todoId) {
        if (!todoId || mutator.running) return;
        root.busy = true;
        root.error = "";
        root.statusMessage = "Sending to Dan via xiaserver/checkin...";
        mutator.actionKind = "assign";
        mutator.command = [todoBin, "assign", "--json", todoId, "dan"];
        mutator.running = true;
    }

    function deferTask(todoId, when) {
        if (!todoId || !when || mutator.running) return;
        root.busy = true;
        root.error = "";
        root.statusMessage = "Deferring task (" + when + ")...";
        mutator.actionKind = "defer";
        mutator.command = [todoBin, "defer", "--json", todoId, when];
        mutator.running = true;
    }

    function wakeTask(todoId) {
        if (!todoId || mutator.running) return;
        root.busy = true;
        root.error = "";
        root.statusMessage = "Waking task...";
        mutator.actionKind = "wake";
        mutator.command = [todoBin, "wake", "--json", todoId];
        mutator.running = true;
    }

    function spawnAgent(todoId) {
        if (!todoId || mutator.running) return;
        root.busy = true;
        root.error = "";
        root.statusMessage = "Spawning & tagging another T3 Code agent...";
        mutator.actionKind = "spawn";
        mutator.command = [todoBin, "spawn", "--json", todoId];
        mutator.running = true;
    }

    function openSession(todoId, threadId) {
        if (!todoId) return;
        let cmd = [todoBin, "open", todoId];
        if (threadId) cmd.push("--thread", threadId);
        Desktop.run(cmd);
        Desktop.closeLauncher();
    }

    property Process loader: Process {
        stdout: StdioCollector {
            onStreamFinished: {
                root.loading = false;
                try {
                    const data = JSON.parse(text || "{}");
                    if (data.error) {
                        root.error = String(data.error);
                    } else if (Array.isArray(data.todos)) {
                        root.todos = data.todos;
                    }
                } catch (e) {
                    root.error = "Could not parse todo list.";
                }
            }
        }
        onExited: (code) => {
            root.loading = false;
            if (code !== 0 && !root.error) root.error = "Todo refresh failed (exit " + code + ").";
        }
    }

    property Process benLoader: Process {
        command: [root.todoBin, "ls", "--json", "--ben"]
        stdout: StdioCollector {
            onStreamFinished: {
                try {
                    const data = JSON.parse(text || "{}");
                    if (Array.isArray(data.todos)) root.benTodos = data.todos;
                } catch (e) {}
            }
        }
    }
    property Timer benPoll: Timer {
        interval: 60000
        repeat: true
        running: true
        triggeredOnStart: true
        onTriggered: root.refreshBen()
    }

    property Process syncer: Process {
        stdout: StdioCollector {
            onStreamFinished: {
                try {
                    const data = JSON.parse(text || "{}");
                    if (Array.isArray(data.updated) && data.updated.length > 0) {
                        root.refresh(false);
                    }
                } catch (e) {}
            }
        }
    }

    property Process mutator: Process {
        property string actionKind: ""
        stdout: StdioCollector {
            onStreamFinished: {
                root.busy = false;
                try {
                    const data = JSON.parse(text || "{}");
                    if (data.error) {
                        root.error = String(data.error);
                        root.statusMessage = "";
                    } else {
                        if (mutator.actionKind === "add") {
                            if (Array.isArray(data.chain) && data.chain.length > 1) {
                                root.statusMessage = "Created " + data.chain.length + "-step dependency chain.";
                            } else {
                                const hasT3 = Boolean(data.t3_thread_url);
                                const sentDan = data.owner === "dan";
                                root.statusMessage = sentDan
                                    ? "Sent to Dan on xiaserver/checkin."
                                    : (data.status === "blocked"
                                        ? "Saved (waiting on parent task)."
                                        : (hasT3 ? "Created + T3 Code session prepping." : "Task saved."));
                            }
                            root.created(data);
                        } else if (mutator.actionKind === "done") {
                            const unb = Array.isArray(data.unblocked) ? data.unblocked.length : 0;
                            const fup = data.followup_todo && data.followup_todo.owner ? (" Handed off to @" + data.followup_todo.owner + ".") : "";
                            root.statusMessage = (unb > 0 ? ("Marked done (unblocked " + unb + " task" + (unb === 1 ? "" : "s") + ").") : "Marked done.") + fup;
                        } else if (mutator.actionKind === "assign") {
                            root.statusMessage = "Sent to Dan (xiaserver/checkin).";
                        } else if (mutator.actionKind === "defer") {
                            root.statusMessage = "Deferred task & updated Calendar.";
                        } else if (mutator.actionKind === "wake") {
                            root.statusMessage = "Task back in open queue.";
                        } else if (mutator.actionKind === "spawn") {
                            root.statusMessage = "Spawned & tagged new T3 Code agent.";
                        }
                        root.refresh(false);
                    }
                } catch (e) {
                    root.error = "Action failed.";
                    root.statusMessage = "";
                }
            }
        }
        onExited: (code) => {
            root.busy = false;
            if (code !== 0 && !root.error) root.error = "Command failed (exit " + code + ").";
        }
    }
}
