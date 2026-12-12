import QtQuick
import QtQuick.Controls as Controls
import QtQuick.Layouts

ColumnLayout {
    id: panel
    anchors.margins: 16
    spacing: 10

    property string owner: "ben"        // "ben" | "dan"
    property string prepMode: "plan"    // "plan" | "draft" | "none"
    property string dueToken: ""        // "", "@eod", "@tomorrow", "@fri", "@in2h"
    property string deferOpenId: ""     // todo id whose inline defer strip is expanded
    property string doneOpenId: ""      // todo id whose inline done/handoff strip is expanded
    property int acIndex: 0

    readonly property var defaultTags: [
        "#personal", "#health", "#meetings", "#customers", "#graphide", "#comms-hub",
        "#ci-base", "#website", "#grail", "#nixos", "#outbound", "#admin"
    ]
    readonly property var defaultAt: [
        "@dan", "@ben", "@eod", "@eow", "@today", "@tomorrow", "@mon", "@tue", "@wed", "@thu", "@fri",
        "@in2h", "@in1d", "@draft", "@no-session", "@9am", "@12pm", "@2pm", "@4pm", "@6pm"
    ]
    readonly property var defaultPrio: ["!p0", "!p1", "!p2", "!p3"]

    readonly property var activeToken: {
        const text = taskInput.text || "";
        const pos = taskInput.cursorPosition;
        const left = text.slice(0, pos);
        const m = left.match(/(?:^|\s)([#@!][A-Za-z0-9_:-]*)$/);
        if (!m) return null;
        const tok = m[1];
        const start = pos - tok.length;
        return { token: tok, start: start, end: pos, prefix: tok.charAt(0) };
    }

    readonly property var completions: {
        if (!activeToken || !taskInput.activeFocus) return [];
        const tok = activeToken.token.toLowerCase();
        let pool = [];
        if (activeToken.prefix === "#") {
            const seen = {};
            for (let i = 0; i < defaultTags.length; i++) {
                seen[defaultTags[i]] = true;
                pool.push(defaultTags[i]);
            }
            for (let j = 0; j < TodoHubState.todos.length; j++) {
                const p = (TodoHubState.todos[j].project || "").trim();
                if (p) {
                    const tag = "#" + p;
                    if (!seen[tag]) {
                        seen[tag] = true;
                        pool.push(tag);
                    }
                }
            }
        } else if (activeToken.prefix === "@") {
            pool = defaultAt.slice();
            for (let m = 0; m < TodoHubState.todos.length; m++) {
                const tid = TodoHubState.todos[m].id;
                if (tid) pool.push("@after:" + tid);
            }
        } else if (activeToken.prefix === "!") {
            pool = defaultPrio;
        }
        const out = [];
        for (let k = 0; k < pool.length; k++) {
            if (pool[k].toLowerCase().indexOf(tok) === 0 && pool[k].toLowerCase() !== tok) {
                out.push(pool[k]);
            }
        }
        return out.slice(0, 8);
    }

    onCompletionsChanged: {
        if (acIndex >= completions.length) acIndex = 0;
    }

    function applyCompletion(choice) {
        if (!activeToken || !choice) return;
        const text = taskInput.text || "";
        const before = text.slice(0, activeToken.start);
        const after = text.slice(activeToken.end);
        const spacer = (after.length > 0 && after.charAt(0) === " ") ? "" : " ";
        taskInput.text = before + choice + spacer + after;
        taskInput.cursorPosition = before.length + choice.length + spacer.length;
        acIndex = 0;
        taskInput.forceActiveFocus();
    }

    // Vim-style Ctrl+W: delete previous word before cursor.
    function deleteWordBack(field) {
        const text = field.text || "";
        const pos = field.cursorPosition;
        if (pos <= 0) return;
        let i = pos;
        while (i > 0 && /\s/.test(text.charAt(i - 1))) i--;
        while (i > 0 && !/\s/.test(text.charAt(i - 1))) i--;
        field.text = text.slice(0, i) + text.slice(pos);
        field.cursorPosition = i;
    }

    // Vim-style Ctrl+U: delete to start of current line.
    function deleteToLineStart(field) {
        const text = field.text || "";
        const pos = field.cursorPosition;
        if (pos <= 0) return;
        const nl = text.lastIndexOf("\n", pos - 1);
        const start = nl >= 0 ? nl + 1 : 0;
        field.text = text.slice(0, start) + text.slice(pos);
        field.cursorPosition = start;
    }

    function takeFocus() {
        taskInput.forceActiveFocus();
        TodoHubState.refresh(true);
    }

    function submit() {
        const text = taskInput.text.trim();
        if (!text || TodoHubState.busy) return;
        TodoHubState.addTask(text, notesInput.text, panel.owner, panel.prepMode, panel.dueToken);
    }

    function formatDue(iso) {
        if (!iso) return "";
        const d = new Date(iso);
        if (isNaN(d.getTime())) return "";
        const diffMs = d.getTime() - Date.now();
        if (diffMs < 0) {
            const mins = Math.round(-diffMs / 60000);
            if (mins < 60) return "Overdue " + mins + "m";
            const hrs = Math.round(mins / 60);
            if (hrs < 48) return "Overdue " + hrs + "h";
            return "Overdue " + Math.round(hrs / 24) + "d";
        }
        return Qt.formatDateTime(d, "ddd MMM d, h:mm ap");
    }

    function dueColor(iso) {
        if (!iso) return Theme.muted;
        const d = new Date(iso);
        if (isNaN(d.getTime())) return Theme.muted;
        const diffMs = d.getTime() - Date.now();
        if (diffMs < 0) return Theme.danger;
        if (diffMs < 24 * 3600 * 1000) return Theme.accent;
        return Theme.muted;
    }

    function blockedLabel(todo) {
        const arr = todo.blocked_by || [];
        if (!arr.length) return "";
        const bits = [];
        for (let i = 0; i < arr.length; i++) {
            bits.push((arr[i].title || arr[i].id) + (arr[i].owner ? (" (@" + arr[i].owner + ")") : ""));
        }
        return "Waiting on: " + bits.join(", ");
    }

    function chainAfter(todoId) {
        const prefix = "@after:" + todoId + " ";
        if (taskInput.text.indexOf(prefix) < 0) {
            taskInput.text = taskInput.text ? (taskInput.text.trim() + " " + prefix) : prefix;
        }
        taskInput.cursorPosition = taskInput.text.length;
        taskInput.forceActiveFocus();
    }

    function t3Badge(todo) {
        if (todo.status === "blocked") return "Blocked";
        const s = todo.t3_status || "";
        if (s === "ready") return "T3 Ready";
        if (s === "prepping" || s === "pending") return "Prepping...";
        if (s === "working") return "Working";
        if (s === "failed") return "Retry T3";
        return todo.t3_thread_url ? "Open T3" : "Start T3";
    }

    Keys.onEscapePressed: Desktop.closeLauncher()

    Connections {
        target: TodoHubState
        function onCreated() {
            taskInput.text = "";
            notesInput.text = "";
            panel.dueToken = "";
            if (panel.visible) taskInput.forceActiveFocus();
        }
    }

    Masthead {}

    // Quick-capture title input
    Controls.TextField {
        id: taskInput
        Layout.fillWidth: true
        implicitHeight: 42
        maximumLength: 300
        placeholderText: "New task... (use `->` for chains, #tag, @dan/@eod/@fri/@in2h, !p0-p3)"
        color: Theme.text
        placeholderTextColor: Theme.muted
        font { family: Theme.serif; weight: Theme.weight; pixelSize: 16 }
        leftPadding: 12
        rightPadding: 12
        selectionColor: Theme.secondary
        selectedTextColor: Theme.text
        enabled: !TodoHubState.busy
        Keys.onPressed: (event) => {
            if ((event.modifiers & Qt.ControlModifier) && event.key === Qt.Key_W) {
                panel.deleteWordBack(taskInput);
                event.accepted = true;
                return;
            }
            if ((event.modifiers & Qt.ControlModifier) && event.key === Qt.Key_U) {
                panel.deleteToLineStart(taskInput);
                event.accepted = true;
                return;
            }
            if (panel.completions.length > 0) {
                if (event.key === Qt.Key_Tab) {
                    panel.applyCompletion(panel.completions[panel.acIndex] || panel.completions[0]);
                    event.accepted = true;
                    return;
                }
                if (event.key === Qt.Key_Right && taskInput.cursorPosition === taskInput.text.length) {
                    panel.acIndex = (panel.acIndex + 1) % panel.completions.length;
                    event.accepted = true;
                    return;
                }
                if (event.key === Qt.Key_Down) {
                    panel.acIndex = (panel.acIndex + 1) % panel.completions.length;
                    event.accepted = true;
                    return;
                }
                if (event.key === Qt.Key_Up) {
                    panel.acIndex = (panel.acIndex - 1 + panel.completions.length) % panel.completions.length;
                    event.accepted = true;
                    return;
                }
            }
            if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter) {
                if (event.modifiers & Qt.ShiftModifier) {
                    notesInput.forceActiveFocus();
                    event.accepted = true;
                    return;
                }
                panel.submit();
                event.accepted = true;
                return;
            }
            if (event.key === Qt.Key_Down && panel.completions.length === 0) {
                notesInput.forceActiveFocus();
                event.accepted = true;
                return;
            }
            if (event.key === Qt.Key_Escape) {
                Desktop.closeLauncher();
                event.accepted = true;
            }
        }
        background: Rectangle {
            color: Theme.sunken
            Rectangle {
                anchors { left: parent.left; right: parent.right; bottom: parent.bottom }
                height: 1
                color: taskInput.activeFocus ? Theme.text : Theme.rule
            }
        }
    }

    // Inline autocomplete strip for #tags, @mentions/@times/@modes, !priorities
    RowLayout {
        Layout.fillWidth: true
        spacing: 6
        visible: panel.completions.length > 0
        Caption { text: "Tab:" }
        Repeater {
            model: panel.completions
            delegate: Choice {
                required property string modelData
                required property int index
                text: modelData
                active: index === panel.acIndex
                onClicked: panel.applyCompletion(modelData)
            }
        }
        Item { Layout.fillWidth: true }
    }

    // Optional description / notes input
    Rectangle {
        Layout.fillWidth: true
        implicitHeight: Math.max(46, Math.min(96, notesInput.contentHeight + 16))
        color: Theme.sunken
        border.width: 1
        border.color: notesInput.activeFocus ? Theme.text : Theme.rule

        Controls.TextArea {
            id: notesInput
            anchors.fill: parent
            placeholderText: "Description / context (optional, Ctrl+Enter to create, Ctrl+W deletes word)"
            color: Theme.text
            placeholderTextColor: Theme.muted
            font { family: Theme.serif; weight: Theme.weight; pixelSize: 14 }
            wrapMode: TextEdit.Wrap
            leftPadding: 12
            rightPadding: 12
            topPadding: 8
            bottomPadding: 8
            selectionColor: Theme.secondary
            selectedTextColor: Theme.text
            enabled: !TodoHubState.busy
            background: null
            Keys.onPressed: (event) => {
                if ((event.modifiers & Qt.ControlModifier) && event.key === Qt.Key_W) {
                    panel.deleteWordBack(notesInput);
                    event.accepted = true;
                    return;
                }
                if ((event.modifiers & Qt.ControlModifier) && event.key === Qt.Key_U) {
                    panel.deleteToLineStart(notesInput);
                    event.accepted = true;
                    return;
                }
                if ((event.modifiers & Qt.ControlModifier) && (event.key === Qt.Key_Return || event.key === Qt.Key_Enter)) {
                    panel.submit();
                    event.accepted = true;
                    return;
                }
                if (event.key === Qt.Key_Up && notesInput.cursorPosition === 0) {
                    taskInput.forceActiveFocus();
                    event.accepted = true;
                    return;
                }
                if (event.key === Qt.Key_Escape) {
                    Desktop.closeLauncher();
                    event.accepted = true;
                }
            }
        }
    }

    // Quick due-date chips
    RowLayout {
        Layout.fillWidth: true
        spacing: 6
        Caption { text: "Due:" }
        Repeater {
            model: [
                { label: "None", tok: "" },
                { label: "Today EOD", tok: "@eod" },
                { label: "Tomorrow", tok: "@tomorrow" },
                { label: "Fri", tok: "@fri" },
                { label: "+2h", tok: "@in2h" }
            ]
            delegate: Choice {
                required property var modelData
                text: modelData.label
                active: panel.dueToken === modelData.tok
                onClicked: panel.dueToken = modelData.tok
            }
        }
        Item { Layout.fillWidth: true }
        Caption { text: "Chain: A @dan -> B @ben" }
    }

    // Mode + Assignee toggles
    RowLayout {
        Layout.fillWidth: true
        spacing: 8
        Caption { text: "For:" }
        Choice {
            text: "Ben"
            active: panel.owner === "ben"
            onClicked: panel.owner = "ben"
        }
        Choice {
            text: "Dan"
            active: panel.owner === "dan"
            onClicked: panel.owner = "dan"
        }
        Item { width: 8 }
        Caption { text: "T3:" }
        Choice {
            text: "Research"
            active: panel.prepMode === "plan"
            onClicked: panel.prepMode = "plan"
        }
        Choice {
            text: "Auto-Draft"
            active: panel.prepMode === "draft"
            onClicked: panel.prepMode = "draft"
        }
        Choice {
            text: "None"
            active: panel.prepMode === "none"
            onClicked: panel.prepMode = "none"
        }
        Item { Layout.fillWidth: true }
        Action {
            text: TodoHubState.busy ? "Working..." : (panel.owner === "dan" ? "Send to Dan" : "Create")
            active: true
            enabled: taskInput.text.trim() !== "" && !TodoHubState.busy
            onClicked: panel.submit()
        }
    }

    // Feedback / error line
    RowLayout {
        Layout.fillWidth: true
        visible: TodoHubState.error !== "" || TodoHubState.statusMessage !== ""
        Caption {
            Layout.fillWidth: true
            text: TodoHubState.error !== "" ? TodoHubState.error : TodoHubState.statusMessage
            color: TodoHubState.error !== "" ? Theme.danger : Theme.accent
            elide: Text.ElideRight
        }
    }

    Rule {}

    // Filter bar for open / blocked todos
    RowLayout {
        Layout.fillWidth: true
        spacing: 8
        Choice {
            text: "Ben"
            active: TodoHubState.filterFounder === "ben"
            onClicked: TodoHubState.setFilter("ben")
        }
        Choice {
            text: "Dan"
            active: TodoHubState.filterFounder === "dan"
            onClicked: TodoHubState.setFilter("dan")
        }
        Choice {
            text: "Blocked"
            active: TodoHubState.filterFounder === "blocked"
            onClicked: TodoHubState.setFilter("blocked")
        }
        Choice {
            text: "Deferred"
            active: TodoHubState.filterFounder === "deferred"
            onClicked: TodoHubState.setFilter("deferred")
        }
        Choice {
            text: "Delivered"
            active: TodoHubState.filterFounder === "delivered"
            onClicked: TodoHubState.setFilter("delivered")
        }
        Choice {
            text: "Both"
            active: TodoHubState.filterFounder === "all"
            onClicked: TodoHubState.setFilter("all")
        }
        Item { Layout.fillWidth: true }
        Caption {
            text: TodoHubState.loading
                ? "Refreshing..."
                : (TodoHubState.todos.length + (TodoHubState.filterFounder === "delivered" ? " delivered" : " open"))
        }
        Action {
            text: "Refresh"
            enabled: !TodoHubState.loading
            onClicked: TodoHubState.refresh(true)
        }
    }

    // Open todos list
    Controls.ScrollView {
        Layout.fillWidth: true
        Layout.fillHeight: true
        contentWidth: availableWidth
        clip: true

        ColumnLayout {
            width: parent.width
            spacing: 8

            Caption {
                visible: !TodoHubState.loading && TodoHubState.todos.length === 0
                text: "No open tasks. Type above and hit Enter."
                Layout.topMargin: 12
            }

            Repeater {
                model: TodoHubState.todos
                delegate: Rectangle {
                    required property var modelData
                    Layout.fillWidth: true
                    implicitHeight: rowCol.implicitHeight + 16
                    color: Theme.sunken
                    border.width: 1
                    border.color: modelData.t3_status === "ready" ? Theme.accent : Theme.rule

                    ColumnLayout {
                        id: rowCol
                        anchors { fill: parent; margins: 8 }
                        spacing: 4

                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 8

                            Caption {
                                text: (modelData.priority || "p2").toUpperCase()
                                color: modelData.priority === "p0" ? Theme.danger
                                     : (modelData.priority === "p1" ? Theme.accent : Theme.muted)
                            }
                            Text {
                                Layout.fillWidth: true
                                text: modelData.title || ""
                                color: Theme.text
                                font { family: Theme.serif; weight: Theme.weight; pixelSize: 15 }
                                elide: Text.ElideRight
                            }
                            Caption {
                                visible: Boolean(modelData.created_by && modelData.created_by !== modelData.owner)
                                text: "from " + modelData.created_by
                                color: Theme.accent
                            }
                            Caption {
                                visible: Boolean(modelData.owner)
                                text: "@" + modelData.owner
                            }
                            Caption {
                                visible: Boolean(modelData.claimed_by)
                                text: "claimed:" + (modelData.claimed_by || "")
                                color: Theme.accent
                            }
                            Caption {
                                visible: Boolean(modelData.calendar_event_id)
                                text: "Cal"
                                color: Theme.accent
                            }
                            Caption {
                                visible: Boolean(modelData.due_at)
                                text: panel.formatDue(modelData.due_at)
                                color: panel.dueColor(modelData.due_at)
                            }
                        }

                        Caption {
                            Layout.fillWidth: true
                            visible: Boolean(modelData.status === "blocked" && modelData.blocked_by && modelData.blocked_by.length > 0)
                            text: panel.blockedLabel(modelData)
                            color: Theme.accent
                            elide: Text.ElideRight
                        }

                        Caption {
                            Layout.fillWidth: true
                            visible: Boolean(modelData.status === "open" && modelData.unblocked_reason)
                            text: "Unblocked: " + (modelData.unblocked_reason || "")
                            color: Theme.accent
                            elide: Text.ElideRight
                        }

                        Text {
                            Layout.fillWidth: true
                            visible: Boolean(modelData.notes && modelData.notes.trim() !== "")
                            text: modelData.notes || ""
                            color: Theme.muted
                            font { family: Theme.serif; weight: Theme.weight; pixelSize: 13 }
                            wrapMode: Text.Wrap
                            maximumLineCount: 2
                            elide: Text.ElideRight
                        }

                        // Structured handoff details (completed / remaining / blockers / deliverables)
                        Caption {
                            Layout.fillWidth: true
                            visible: Boolean(modelData.completed && modelData.completed.length > 0)
                            text: "Done: " + (modelData.completed || []).join("; ")
                            color: Theme.accent
                            elide: Text.ElideRight
                        }
                        Caption {
                            Layout.fillWidth: true
                            visible: Boolean(modelData.remaining && modelData.remaining.length > 0)
                            text: "Left: " + (modelData.remaining || []).join("; ")
                            color: Theme.text
                            elide: Text.ElideRight
                        }
                        Caption {
                            Layout.fillWidth: true
                            visible: Boolean(modelData.blockers && modelData.blockers.length > 0)
                            text: "Blocker: " + (modelData.blockers || []).join("; ")
                            color: Theme.danger
                            elide: Text.ElideRight
                        }
                        Caption {
                            Layout.fillWidth: true
                            visible: Boolean(modelData.completion_note && !(modelData.completed && modelData.completed.length > 0) && !(modelData.remaining && modelData.remaining.length > 0))
                            text: "Note: " + (modelData.completion_note || "")
                            color: Theme.muted
                            elide: Text.ElideRight
                        }
                        Flow {
                            Layout.fillWidth: true
                            spacing: 6
                            visible: Boolean(modelData.deliverables && modelData.deliverables.length > 0)
                            Repeater {
                                model: modelData.deliverables || []
                                delegate: Action {
                                    required property var modelData
                                    text: "[" + (modelData.kind || "doc") + "] " + (modelData.title || modelData.url || "Link")
                                    active: true
                                    enabled: Boolean(modelData.url)
                                    onClicked: TodoHubState.openUrl(modelData.url)
                                }
                            }
                        }
                        Caption {
                            Layout.fillWidth: true
                            visible: {
                                const ws = modelData.waiters || [];
                                for (let i = 0; i < ws.length; i++) {
                                    if (ws[i] && !ws[i].fired_at) return true;
                                }
                                return false;
                            }
                            text: {
                                const ws = (modelData.waiters || []).filter(w => w && !w.fired_at);
                                return "Waiting chats (" + ws.length + "): " + ws.map(w => w.label || w.t3_thread_id || w.t3_project || w.id).join(", ");
                            }
                            color: Theme.accent
                            elide: Text.ElideRight
                        }

                        // Multi-agent T3 Code thread chips
                        Flow {
                            Layout.fillWidth: true
                            spacing: 6
                            visible: Boolean(modelData.t3_threads && modelData.t3_threads.length > 0)
                            Repeater {
                                model: modelData.t3_threads || []
                                delegate: Action {
                                    required property var modelData
                                    text: (modelData.label || modelData.role || "T3") + ": " + (modelData.status || "open")
                                    active: modelData.status === "ready" || modelData.status === "working"
                                    onClicked: TodoHubState.openSession(rowCol.parent.modelData.id, modelData.thread_id)
                                }
                            }
                        }

                        // Inline quick-defer strip
                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 6
                            visible: panel.deferOpenId === modelData.id
                            Caption { text: "Defer:" }
                            Repeater {
                                model: [
                                    { label: "+2h", val: "@in2h" },
                                    { label: "Tomorrow", val: "@tomorrow" },
                                    { label: "Fri", val: "@fri" },
                                    { label: "Next Mon", val: "@mon" }
                                ]
                                delegate: Choice {
                                    required property var modelData
                                    text: modelData.label
                                    onClicked: {
                                        const tid = panel.deferOpenId;
                                        panel.deferOpenId = "";
                                        TodoHubState.deferTask(tid, modelData.val);
                                    }
                                }
                            }
                            Item { Layout.fillWidth: true }
                        }

                        // Inline structured Done / Handoff strip
                        ColumnLayout {
                            Layout.fillWidth: true
                            spacing: 6
                            visible: panel.doneOpenId === modelData.id

                            Controls.TextField {
                                id: doneCompletedInput
                                Layout.fillWidth: true
                                implicitHeight: 32
                                placeholderText: "What was completed? (optional)"
                                color: Theme.text
                                placeholderTextColor: Theme.muted
                                font { family: Theme.serif; weight: Theme.weight; pixelSize: 13 }
                                leftPadding: 8
                                rightPadding: 8
                                background: Rectangle { color: Theme.bg; border.width: 1; border.color: doneCompletedInput.activeFocus ? Theme.accent : Theme.rule }
                            }
                            Controls.TextField {
                                id: doneRemainingInput
                                Layout.fillWidth: true
                                implicitHeight: 32
                                placeholderText: "What still needs to be done? (optional)"
                                color: Theme.text
                                placeholderTextColor: Theme.muted
                                font { family: Theme.serif; weight: Theme.weight; pixelSize: 13 }
                                leftPadding: 8
                                rightPadding: 8
                                background: Rectangle { color: Theme.bg; border.width: 1; border.color: doneRemainingInput.activeFocus ? Theme.accent : Theme.rule }
                            }
                            Controls.TextField {
                                id: doneDocInput
                                Layout.fillWidth: true
                                implicitHeight: 32
                                placeholderText: "Deliverable link: Spacesheep, PR, doc URL (optional)"
                                color: Theme.text
                                placeholderTextColor: Theme.muted
                                font { family: Theme.serif; weight: Theme.weight; pixelSize: 13 }
                                leftPadding: 8
                                rightPadding: 8
                                background: Rectangle { color: Theme.bg; border.width: 1; border.color: doneDocInput.activeFocus ? Theme.accent : Theme.rule }
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: 6
                                Action {
                                    text: "Save Done"
                                    active: true
                                    enabled: !TodoHubState.busy
                                    onClicked: {
                                        const tid = modelData.id;
                                        const opts = { completed: doneCompletedInput.text, remaining: doneRemainingInput.text, docUrl: doneDocInput.text };
                                        doneCompletedInput.text = "";
                                        doneRemainingInput.text = "";
                                        doneDocInput.text = "";
                                        panel.doneOpenId = "";
                                        TodoHubState.markDone(tid, opts);
                                    }
                                }
                                Action {
                                    text: "Done + -> Dan"
                                    enabled: !TodoHubState.busy
                                    onClicked: {
                                        const tid = modelData.id;
                                        const opts = { completed: doneCompletedInput.text, remaining: doneRemainingInput.text, docUrl: doneDocInput.text, handoffTo: "dan" };
                                        doneCompletedInput.text = "";
                                        doneRemainingInput.text = "";
                                        doneDocInput.text = "";
                                        panel.doneOpenId = "";
                                        TodoHubState.markDone(tid, opts);
                                    }
                                }
                                Action {
                                    text: "Done + -> Ben"
                                    enabled: !TodoHubState.busy
                                    onClicked: {
                                        const tid = modelData.id;
                                        const opts = { completed: doneCompletedInput.text, remaining: doneRemainingInput.text, docUrl: doneDocInput.text, handoffTo: "ben" };
                                        doneCompletedInput.text = "";
                                        doneRemainingInput.text = "";
                                        doneDocInput.text = "";
                                        panel.doneOpenId = "";
                                        TodoHubState.markDone(tid, opts);
                                    }
                                }
                                Item { Layout.fillWidth: true }
                                Action {
                                    text: "Cancel"
                                    onClicked: panel.doneOpenId = ""
                                }
                            }
                        }

                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 6

                            Caption {
                                Layout.fillWidth: true
                                text: modelData.t3_summary
                                    ? modelData.t3_summary
                                    : (modelData.project ? ("#" + modelData.project) : "")
                                elide: Text.ElideRight
                                visible: text !== ""
                            }
                            Item {
                                Layout.fillWidth: true
                                visible: !modelData.t3_summary && !modelData.project
                            }
                            Action {
                                text: "Chain +"
                                onClicked: panel.chainAfter(modelData.id)
                            }
                            Action {
                                visible: modelData.status === "open"
                                text: "+ Agent"
                                enabled: !TodoHubState.busy
                                onClicked: TodoHubState.spawnAgent(modelData.id)
                            }
                            Action {
                                visible: !(modelData.t3_threads && modelData.t3_threads.length > 0)
                                text: panel.t3Badge(modelData)
                                active: modelData.t3_status === "ready"
                                enabled: modelData.status !== "blocked"
                                onClicked: TodoHubState.openSession(modelData.id, "")
                            }
                            Action {
                                visible: modelData.status === "snoozed"
                                text: "Wake"
                                active: true
                                enabled: !TodoHubState.busy
                                onClicked: TodoHubState.wakeTask(modelData.id)
                            }
                            Action {
                                visible: modelData.status === "open"
                                text: "Defer"
                                enabled: !TodoHubState.busy
                                onClicked: {
                                    panel.doneOpenId = "";
                                    panel.deferOpenId = (panel.deferOpenId === modelData.id ? "" : modelData.id);
                                }
                            }
                            Action {
                                visible: modelData.status !== "done" && modelData.owner !== "dan"
                                text: "-> Dan"
                                enabled: !TodoHubState.busy
                                onClicked: TodoHubState.assignDan(modelData.id)
                            }
                            Action {
                                visible: modelData.status !== "done"
                                text: "Handoff"
                                active: panel.doneOpenId === modelData.id
                                enabled: !TodoHubState.busy
                                onClicked: {
                                    panel.deferOpenId = "";
                                    panel.doneOpenId = (panel.doneOpenId === modelData.id ? "" : modelData.id);
                                }
                            }
                            Action {
                                visible: modelData.status !== "done"
                                text: "Done"
                                enabled: !TodoHubState.busy
                                onClicked: TodoHubState.markDone(modelData.id)
                            }
                        }
                    }
                }
            }
        }
    }
}
