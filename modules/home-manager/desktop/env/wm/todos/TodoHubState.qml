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

    function refresh(syncFirst) {
        if (loader.running) return;
        root.loading = true;
        root.error = "";
        let args = [todoBin, "ls", "--json"];
        if (filterFounder === "all") args.push("--all");
        else if (filterFounder === "dan") args.push("--dan");
        else args.push("--ben");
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

    function addTask(rawText, notes, owner, prepMode) {
        const text = (rawText || "").trim();
        if (!text || mutator.running) return;
        root.busy = true;
        root.error = "";
        root.statusMessage = owner === "dan"
            ? "Sending to Dan (xiaserver/checkin)..."
            : (prepMode === "none" ? "Saving task..." : "Creating task & spawning T3 Code prep session...");

        let args = [todoBin, "add", "--json", "--quiet"];
        if (owner === "dan" && text.toLowerCase().indexOf("@dan") < 0 && text.toLowerCase().indexOf("@ben") < 0) {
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

    function markDone(todoId) {
        if (!todoId || mutator.running) return;
        root.busy = true;
        root.error = "";
        root.statusMessage = "Completing task...";
        mutator.actionKind = "done";
        mutator.command = [todoBin, "done", "--json", todoId];
        mutator.running = true;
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

    function openSession(todoId) {
        if (!todoId) return;
        Desktop.run([todoBin, "open", todoId]);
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
                            const hasT3 = Boolean(data.t3_thread_url);
                            const sentDan = data.owner === "dan";
                            root.statusMessage = sentDan
                                ? "Sent to Dan on xiaserver/checkin."
                                : (hasT3 ? "Created + T3 Code session prepping." : "Task saved.");
                            root.created(data);
                        } else if (mutator.actionKind === "done") {
                            root.statusMessage = "Marked done.";
                        } else if (mutator.actionKind === "assign") {
                            root.statusMessage = "Sent to Dan (xiaserver/checkin).";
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
