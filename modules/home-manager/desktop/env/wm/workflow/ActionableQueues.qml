import QtQuick
import QtQuick.Controls as Controls
import QtQuick.Layouts
import Quickshell
import Quickshell.Wayland

// The right widget column: what is waiting on Ben, in three tabs.
//
//   Tasks       the shared founder list (TodoHubState, the same list Super T
//               captures into): what an agent has prepped, what Dan handed
//               over or unblocked, what is due. A row opens its T3 Code
//               thread, or the task panel when it has none.
//   T3 Waiting  threads whose agent has finished and wait on a reply, with
//               the After KPI gate's verdict on each. While the gate is
//               locked the deferred ones are only counted.
//   Schedule    what is left of today's calendar.
//
// The window is the sidebar's: the same rectangle from the plate's layout
// contract, behind the windows, never taking the keyboard, in one hairline.
// Keep the block below in step with Sidebar.qml if the contract changes there.
PanelWindow {
    id: panel
    readonly property bool left: PlateState.layout.todo.edge === "left"
    margins {
        top: PlateState.layout.gutter
        bottom: PlateState.layout.gutter
        left: panel.left ? PlateState.layout.todo.margin + PlateState.layout.gutter : 0
        right: panel.left ? 0 : PlateState.layout.todo.margin + PlateState.layout.gutter
    }
    anchors { top: true; bottom: true; right: !panel.left; left: panel.left }
    implicitWidth: PlateState.layout.todo.inset.w
    exclusiveZone: 0
    WlrLayershell.layer: WlrLayer.Bottom
    WlrLayershell.namespace: "graphide-sidebar"
    WlrLayershell.keyboardFocus: WlrKeyboardFocus.None
    color: Theme.raised
    readonly property int side: 16

    readonly property string tab: WorkflowState.tab
    readonly property var t3: WorkflowState.t3
    readonly property var schedule: WorkflowState.schedule
    readonly property var reminders: ReminderState.due
    readonly property var tasks: panel.ordered(TodoHubState.benTodos)
    readonly property var tabs: [
        {name: "tasks", title: "Tasks", count: tasks.length + reminders.length},
        {name: "t3", title: "T3 Waiting", count: WorkflowState.known("t3") ? t3.count || 0 : 0},
        {name: "schedule", title: "Schedule", count: WorkflowState.known("schedule") ? schedule.count || 0 : 0}
    ]
    // The task whose box was ticked, until Done or Keep answers it.
    property string confirming: ""
    // Every deferred thread, not only the first few.
    property bool allDeferred: false
    readonly property int deferRoom: 5

    function step(by) {
        const at = Math.max(0, tabs.findIndex(t => t.name === tab));
        WorkflowState.tab = tabs[(at + by + tabs.length) % tabs.length].name;
    }

    // When a task is due, read against now: null with no date.
    function due(todo) {
        const raw = todo.due_at || todo.deadline;
        if (!raw) return null;
        const at = new Date(/^\d{4}-\d\d-\d\d$/.test(raw) ? raw + "T23:59:00" : raw);
        if (isNaN(at.getTime())) return null;
        const now = new Date(WorkflowState.tick);
        const minutes = Math.round((at.getTime() - now.getTime()) / 60000);
        if (minutes < 0) return {rank: 0, badge: "OVERDUE", tone: "err", when: WorkflowState.span(-minutes) + " late"};
        if (at.toDateString() === now.toDateString()) return {rank: 1, badge: "DUE TODAY", tone: "warn", when: Qt.formatDateTime(at, "h:mm AP")};
        return {rank: 9, badge: "", tone: "", when: "due " + Qt.formatDateTime(at, "ddd d MMM")};
    }
    function unblocked(todo) { return Boolean(todo.unblocked_at || todo.unblocked_reason); }
    function threadOf(todo) {
        const threads = todo.t3_threads || [];
        return threads.length > 0 || Boolean(todo.t3_thread_url);
    }
    // Overdue, due today, unblocked, then by priority; what an agent has ready before what it has not.
    function ordered(todos) {
        const rank = todo => {
            const d = due(todo);
            if (d && d.rank < 9) return d.rank;
            if (unblocked(todo)) return 2;
            const p = /^p[0-3]$/.test(todo.priority || "") ? Number(todo.priority.slice(1)) : 2;
            return 3 + p * 2 + (todo.t3_status === "ready" ? 0 : 1);
        };
        return (todos || []).filter(t => t.status === "open" || !t.status)
            .map((todo, i) => ({todo: todo, rank: rank(todo), i: i}))
            .sort((a, b) => a.rank - b.rank || a.i - b.i).map(e => e.todo);
    }
    // A leading "@5d" is the capture's own shorthand: it goes beside the badge, off the title.
    function titleOf(todo) { return String(todo.title || todo.task || "").replace(/^(?:@\S+\s+)+/, ""); }
    function tagOf(todo) {
        const m = String(todo.title || "").match(/^((?:@\S+\s+)+)/);
        return m ? m[1].trim() : "";
    }
    function ago(iso) {
        const at = new Date(iso);
        return isNaN(at.getTime()) ? "" : WorkflowState.span(Math.max(0, (WorkflowState.tick - at.getTime()) / 60000)) + " ago";
    }
    function whenOf(todo) {
        const d = due(todo);
        if (d) return d.when;
        if (unblocked(todo)) return ("unblocked " + (todo.unblocked_at ? ago(todo.unblocked_at) : "")).trim();
        if (todo.created_by && todo.created_by !== "ben") return "from " + todo.created_by.charAt(0).toUpperCase() + todo.created_by.slice(1) + " · " + ago(todo.created_at);
        return [tagOf(todo), todo.priority === "p0" || todo.priority === "p1" ? todo.priority : ""].filter(s => s !== "").join(" · ");
    }
    function noteOf(todo) {
        if (todo.unblocked_reason) return "Unblocked: " + todo.unblocked_reason;
        if (todo.t3_status === "ready" && todo.t3_summary) return todo.t3_summary;
        return String(todo.description || todo.notes || "").split("\n")[0];
    }
    function openTask(todo) {
        if (threadOf(todo)) TodoHubState.openSession(todo.id, "");
        else Desktop.setLauncherMode("todos");
    }

    // The line under the tabs: what the list is, and at its right a count or
    // the source's age when it is behind.
    component Source: RowLayout {
        id: source
        property string what: ""
        property string count: ""
        property string section: ""
        property color countInk: Theme.grey
        readonly property string note: section !== "" ? WorkflowState.note(section) : ""
        Layout.fillWidth: true
        Layout.leftMargin: panel.side
        Layout.rightMargin: panel.side
        Layout.topMargin: 10
        spacing: 8
        WorkflowMono { text: source.what; size: 10; color: Theme.grey; Layout.fillWidth: true }
        WorkflowMono { text: source.note !== "" ? source.note : source.count; size: 10; color: source.note !== "" ? Theme.warning : source.countInk; elide: Text.ElideNone }
    }

    // One thing waiting: what it is as badges, how long or when at the right,
    // its name, then a line about it. The row is the control; whatever it
    // holds as `actions` stands under the text.
    component QueueRow: Item {
        id: row
        property var badges: []
        property string when: ""
        property string title: ""
        property string note: ""
        property bool dim: false
        property bool tickable: false
        property alias actions: extras.data
        signal activated()
        signal ticked()
        Layout.fillWidth: true
        implicitHeight: body.implicitHeight + 17
        Rectangle { anchors.fill: parent; color: Theme.page; visible: hover.hovered }
        Rectangle { width: 2; height: parent.height; color: Theme.accent; visible: hover.hovered }
        Rule {
            anchors { left: parent.left; right: parent.right; bottom: parent.bottom }
            color: Theme.secondary
        }
        HoverHandler { id: hover }
        MouseArea { anchors.fill: parent; cursorShape: Qt.PointingHandCursor; onClicked: row.activated() }
        ColumnLayout {
            id: body
            x: panel.side
            y: 8
            width: parent.width - 2 * panel.side
            spacing: 3
            RowLayout {
                Layout.fillWidth: true
                spacing: 6
                visible: row.badges.length > 0 || row.when !== "" || row.tickable
                // The box that marks a task done; it asks once before it does.
                Rectangle {
                    visible: row.tickable
                    implicitWidth: 13
                    implicitHeight: 13
                    color: tick.containsMouse ? Theme.secondary : "transparent"
                    Outline { color: tick.containsMouse ? Theme.accentSoft : Theme.grey }
                    MouseArea {
                        id: tick
                        anchors { fill: parent; margins: -5 }
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        onClicked: row.ticked()
                    }
                }
                Repeater {
                    model: row.badges
                    WorkflowBadge { required property var modelData; text: modelData.text; tone: modelData.tone }
                }
                Item { Layout.fillWidth: true }
                WorkflowMono { text: row.when; size: 10; color: Theme.grey; elide: Text.ElideNone }
            }
            Text {
                Layout.fillWidth: true
                text: row.title
                color: row.dim ? Theme.muted : Theme.text
                font.family: Theme.serif
                font.weight: row.dim ? Theme.weight : Theme.strong
                font.pixelSize: 15
                textFormat: Text.PlainText
                wrapMode: Text.WordWrap
                maximumLineCount: 2
                elide: Text.ElideRight
            }
            Caption {
                visible: row.note !== ""
                Layout.fillWidth: true
                text: row.note
                maximumLineCount: 3
                elide: Text.ElideRight
            }
            RowLayout { id: extras; Layout.fillWidth: true; Layout.topMargin: 1; spacing: 6; visible: children.length > 0 }
        }
    }

    // A list longer than the column scrolls, the bar a line in the margin.
    component Scroll: Flickable {
        id: scroll
        default property alias rows: list.data
        Layout.fillWidth: true
        Layout.fillHeight: true
        Layout.topMargin: 4
        clip: true
        contentWidth: width
        contentHeight: list.implicitHeight
        boundsBehavior: Flickable.StopAtBounds
        interactive: contentHeight > height
        Controls.ScrollBar.vertical: Controls.ScrollBar {
            policy: scroll.interactive ? Controls.ScrollBar.AsNeeded : Controls.ScrollBar.AlwaysOff
            implicitWidth: 3
            padding: 0
            background: Item {}
            contentItem: Rectangle { implicitWidth: 3; color: Theme.secondary }
        }
        ColumnLayout { id: list; width: scroll.width; spacing: 0 }
    }

    NeatLine { anchors.fill: parent }

    ColumnLayout {
        anchors { fill: parent; topMargin: panel.side; bottomMargin: 8 }
        spacing: 0

        RowLayout {
            Layout.fillWidth: true
            Layout.leftMargin: panel.side
            Layout.rightMargin: panel.side
            spacing: 8
            Title { text: "Actionable Queues"; Layout.fillWidth: true; Layout.alignment: Qt.AlignBaseline }
            Caption {
                text: WorkflowState.live ? "live" : WorkflowState.receivedAt > 0 ? "feed offline" : "starting…"
                color: WorkflowState.live ? Theme.muted : Theme.warning
                wrapMode: Text.NoWrap
                Layout.alignment: Qt.AlignBaseline
            }
        }

        // The tabs as an index: each a word with its count, the chosen one
        // in the reading ink over the mark; the wheel steps through them.
        Row {
            Layout.leftMargin: panel.side
            Layout.rightMargin: panel.side
            Layout.topMargin: 10
            spacing: 20
            Repeater {
                model: panel.tabs
                Item {
                    id: cell
                    required property var modelData
                    readonly property bool on: panel.tab === modelData.name
                    implicitWidth: word.implicitWidth + (figure.visible ? 6 + figure.implicitWidth : 0)
                    implicitHeight: 28
                    Text {
                        id: word
                        anchors { left: parent.left; baseline: parent.bottom; baselineOffset: -9 }
                        text: cell.modelData.title
                        color: cell.on || hit.containsMouse ? Theme.text : Theme.muted
                        Behavior on color { ColorAnimation { duration: Motion.quick } }
                        font.family: Theme.serif
                        font.weight: Theme.weight
                        font.pixelSize: 15
                        textFormat: Text.PlainText
                    }
                    WorkflowMono {
                        id: figure
                        visible: cell.modelData.count > 0
                        anchors { left: word.right; leftMargin: 6; baseline: word.baseline }
                        text: String(cell.modelData.count)
                        size: 10
                        color: cell.on ? Theme.accentSoft : Theme.grey
                        elide: Text.ElideNone
                    }
                    Rule {
                        mark: true
                        color: Theme.accent
                        anchors.bottom: parent.bottom
                        width: cell.on ? parent.width : 0
                        Behavior on width { NumberAnimation { duration: Motion.move; easing.type: Easing.BezierSpline; easing.bezierCurve: Motion.arrive } }
                    }
                    MouseArea {
                        id: hit
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        onClicked: WorkflowState.tab = cell.modelData.name
                        onWheel: event => panel.step(event.angleDelta.y > 0 ? -1 : 1)
                    }
                    Accessible.role: Accessible.PageTab
                    Accessible.name: modelData.title + (modelData.count > 0 ? " " + modelData.count : "")
                    Accessible.checked: on
                }
            }
        }
        Rule {}

        StackLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            currentIndex: Math.max(0, panel.tabs.findIndex(t => t.name === panel.tab))

            // Tasks.
            ColumnLayout {
                spacing: 0
                Source {
                    what: "todo · shared with Dan"
                    count: TodoHubState.busy ? "saving…" : panel.tasks.length + " open"
                }
                Caption {
                    visible: TodoHubState.error !== ""
                    Layout.fillWidth: true
                    Layout.leftMargin: panel.side
                    Layout.rightMargin: panel.side
                    Layout.topMargin: 6
                    text: TodoHubState.error
                    color: Theme.warning
                }
                // Reminders that are due (Dan's `remind ben` among them) keep their place at the head of the list.
                Item {
                    visible: panel.reminders.length > 0
                    Layout.fillWidth: true
                    Layout.topMargin: 8
                    Layout.preferredHeight: Math.min(250, 20 + 96 * panel.reminders.length)
                    ReminderList {
                        anchors { fill: parent; leftMargin: panel.side; rightMargin: panel.side }
                        embedded: true
                        leftSide: panel.left
                        items: panel.reminders
                        tagged: true
                    }
                }
                Scroll {
                    Caption {
                        visible: panel.tasks.length === 0
                        Layout.fillWidth: true
                        Layout.margins: panel.side
                        text: "Nothing open. Super T captures a task."
                    }
                    Repeater {
                        model: panel.tasks
                        QueueRow {
                            id: task
                            required property var modelData
                            readonly property var dueAt: panel.due(modelData)
                            readonly property bool asking: panel.confirming === modelData.id
                            badges: [].concat(dueAt && dueAt.badge ? [{text: dueAt.badge, tone: dueAt.tone}] : [])
                                .concat(panel.unblocked(modelData) ? [{text: "UNBLOCKED", tone: "teal"}] : [])
                                .concat(modelData.t3_status === "ready" ? [{text: "T3 READY", tone: "teal"}]
                                    : modelData.t3_status === "prepping" ? [{text: "T3 PREPPING", tone: ""}] : [])
                            when: panel.whenOf(modelData)
                            title: panel.titleOf(modelData)
                            note: panel.noteOf(modelData)
                            tickable: !asking
                            onActivated: panel.openTask(modelData)
                            onTicked: panel.confirming = modelData.id
                            actions: [
                                Action { visible: task.asking; text: "Done"; active: true; size: 13; enabled: !TodoHubState.busy
                                    onClicked: { panel.confirming = ""; TodoHubState.markDone(task.modelData.id); } },
                                Action { visible: task.asking; text: "Keep"; size: 13; onClicked: panel.confirming = "" },
                                Action { visible: !task.asking && panel.threadOf(task.modelData); bordered: false; text: "Open thread"; ink: Theme.accentSoft; size: 13
                                    onClicked: TodoHubState.openSession(task.modelData.id, "") },
                                Action { visible: !task.asking; bordered: false; text: "Details"; ink: Theme.muted; size: 13
                                    tip: "Open the task panel (Super T)"; onClicked: Desktop.setLauncherMode("todos") }
                            ]
                        }
                    }
                }
            }

            // T3 Waiting.
            ColumnLayout {
                spacing: 0
                Source {
                    section: "t3"
                    what: (panel.t3.running || 0) + " running · " + (panel.t3.actionableCount || 0) + " waiting on you"
                        + (!panel.t3.deferredHidden && (panel.t3.deferredCount || 0) > 0 ? " · " + panel.t3.deferredCount + " deferred shown" : "")
                    count: WorkflowState.gate.state === "override" ? "override" : WorkflowState.gate.state === "unlocked" ? "gate unlocked" : "statev2 · kpi_gate"
                    countInk: WorkflowState.gate.state === "override" ? Theme.warning : WorkflowState.gate.state === "unlocked" ? Theme.bright : Theme.grey
                }
                Scroll {
                    Caption {
                        visible: WorkflowState.known("t3") && (panel.t3.actionableCount || 0) === 0
                        Layout.fillWidth: true
                        Layout.margins: panel.side
                        text: "Nothing is waiting on you."
                    }
                    Repeater {
                        model: WorkflowState.known("t3") ? panel.t3.actionable || [] : []
                        QueueRow {
                            required property var modelData
                            badges: modelData["class"] === "FIRE" ? [{text: "FIRE", tone: "err"}] : modelData["class"] === "KPI" ? [{text: "KPI", tone: "teal"}] : []
                            when: WorkflowState.span(modelData.waitMinutes) + " waiting"
                            title: modelData.title
                            onActivated: WorkflowState.openThread(modelData.url)
                        }
                    }
                    // Locked: the deferred are a count, and why.
                    RowLayout {
                        visible: WorkflowState.known("t3") && panel.t3.deferredHidden === true && (panel.t3.deferredCount || 0) > 0
                        Layout.fillWidth: true
                        Layout.leftMargin: panel.side
                        Layout.rightMargin: panel.side
                        Layout.topMargin: 10
                        Layout.bottomMargin: 10
                        spacing: 8
                        Caption { text: (panel.t3.deferredCount || 0) + " deferred until KPIs done"; color: Theme.grey; wrapMode: Text.NoWrap; Layout.fillWidth: true }
                        WorkflowMono { text: "gate locked · " + (WorkflowState.kpi.done || 0) + "/" + (WorkflowState.kpi.target || 0); size: 10; color: Theme.grey; elide: Text.ElideNone }
                    }
                    // Open: they are listed, dimmed, the first few unless asked for all.
                    Repeater {
                        model: WorkflowState.known("t3") ? (panel.t3.deferred || []).slice(0, panel.allDeferred ? undefined : panel.deferRoom) : []
                        QueueRow {
                            required property var modelData
                            badges: [{text: "DEFER", tone: ""}]
                            when: WorkflowState.span(modelData.waitMinutes)
                            title: modelData.title
                            dim: true
                            onActivated: WorkflowState.openThread(modelData.url)
                        }
                    }
                    Item {
                        readonly property int more: Math.max(0, (panel.t3.deferred || []).length - panel.deferRoom)
                        visible: WorkflowState.known("t3") && (panel.t3.deferred || []).length > 0 && (more > 0 || WorkflowState.gate.state === "override")
                        Layout.fillWidth: true
                        implicitHeight: 36
                        RowLayout {
                            anchors { fill: parent; leftMargin: panel.side; rightMargin: panel.side }
                            spacing: 8
                            Caption {
                                text: parent.parent.more === 0 ? "" : panel.allDeferred ? "Show fewer deferred" : parent.parent.more + " more deferred"
                                color: fold.containsMouse ? Theme.text : Theme.grey
                                wrapMode: Text.NoWrap
                                Layout.fillWidth: true
                            }
                            WorkflowMono {
                                visible: WorkflowState.gate.state === "override"
                                text: "hidden again at " + WorkflowState.gate.until
                                size: 10
                                color: Theme.grey
                                elide: Text.ElideNone
                            }
                        }
                        MouseArea { id: fold; anchors.fill: parent; enabled: parent.more > 0; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: panel.allDeferred = !panel.allDeferred }
                    }
                }
            }

            // Schedule.
            ColumnLayout {
                spacing: 0
                Source {
                    section: "schedule"
                    what: "comms-hub-ben · calendar"
                    count: (panel.schedule.count || 0) + " remaining today"
                }
                Scroll {
                    Caption {
                        visible: WorkflowState.known("schedule") && (panel.schedule.count || 0) === 0
                        Layout.fillWidth: true
                        Layout.margins: panel.side
                        text: "Clear for the rest of the day."
                    }
                    Item {
                        visible: WorkflowState.known("schedule") && (panel.schedule.count || 0) > 0
                        Layout.fillWidth: true
                        Layout.topMargin: 10
                        implicitHeight: day.implicitHeight + 8
                        // The day's line, with now marked across it.
                        Rule { vertical: true; x: panel.side + 4; y: 4; height: parent.height - 12 }
                        ColumnLayout {
                            id: day
                            x: panel.side + 18
                            width: parent.width - 2 * panel.side - 18
                            spacing: 0
                            Item {
                                Layout.fillWidth: true
                                implicitHeight: 22
                                Rectangle { x: -18; y: 6; width: 14; height: 1; color: Theme.accent }
                                WorkflowMono { text: "NOW · " + WorkflowState.clock; size: 10; color: Theme.bright; font.letterSpacing: 0.6 }
                            }
                            Repeater {
                                model: panel.schedule.events || []
                                Item {
                                    id: slot
                                    required property var modelData
                                    readonly property bool near: modelData.inProgress || modelData.soon
                                    Layout.fillWidth: true
                                    implicitHeight: entry.implicitHeight + 14
                                    Rectangle {
                                        x: -16
                                        y: 5
                                        width: 5
                                        height: 5
                                        color: slot.near ? Theme.warning : Theme.raised
                                        Outline { color: slot.near ? Theme.warning : Theme.grey }
                                    }
                                    ColumnLayout {
                                        id: entry
                                        width: parent.width
                                        spacing: 1
                                        RowLayout {
                                            Layout.fillWidth: true
                                            spacing: 8
                                            WorkflowMono { text: slot.modelData.start; color: slot.near ? Theme.warning : Theme.soft; elide: Text.ElideNone }
                                            WorkflowMono {
                                                Layout.fillWidth: true
                                                text: slot.modelData.inProgress ? "now · " + WorkflowState.span(slot.modelData.minutesLeft) + " left"
                                                    : "in " + WorkflowState.span(slot.modelData.minutesUntil)
                                                color: slot.near ? Theme.warning : Theme.grey
                                            }
                                            WorkflowMono { text: slot.modelData.durationMin + "m"; size: 10; color: Theme.grey; elide: Text.ElideNone }
                                        }
                                        Text {
                                            Layout.fillWidth: true
                                            text: slot.modelData.title
                                            color: Theme.text
                                            font.family: Theme.serif
                                            font.weight: Theme.strong
                                            font.pixelSize: 15
                                            textFormat: Text.PlainText
                                            wrapMode: Text.WordWrap
                                            maximumLineCount: 2
                                            elide: Text.ElideRight
                                        }
                                    }
                                    HoverHandler { cursorShape: Qt.PointingHandCursor }
                                    TapHandler { onTapped: WorkflowState.openGrail() }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
