import QtQuick
import QtQuick.Controls as Controls
import QtQuick.Layouts
import Quickshell
import Quickshell.Wayland

// The left widget column: today, as the work actually runs. Daily KPIs and
// the After KPI gate, outbound waiting on Ben, the dose window with focus
// against drift, and customer CI as one quiet line until something is wrong.
// Every number is WorkflowState's, read live; a source that is down keeps its
// last figures and says how old they are at the right of its heading.
//
// The window is CompanyPanel's company column, measure for measure: the same
// rectangle from the plate's layout contract, the same layer and namespace,
// the same inset from gutter to gutter. Keep the block below in step with
// CompanyPanel.qml if the contract changes there.
PanelWindow {
    id: panel
    readonly property var layout: PlateState.layout
    readonly property var column: layout.company
    readonly property bool atLeft: column.edge === "left"
    readonly property bool reserve: Desktop.settings.reserveWidgetSpace === true
    readonly property int grown: TodoState.grow
    readonly property int shift: column.margin > 0 && layout.todo.edge === column.edge ? grown : 0
    readonly property int reach: layout.reach[column.edge] + (layout.todo.edge === column.edge ? grown : 0)
    anchors { top: true; bottom: true; left: panel.atLeft; right: !panel.atLeft }
    readonly property int offset: reserve && column.margin > 0 ? column.margin + shift - reach : column.margin + shift
    margins { left: panel.atLeft ? panel.offset : 0; right: panel.atLeft ? 0 : panel.offset }
    implicitWidth: column.w
    exclusiveZone: reserve && column.margin === 0 ? reach : 0
    WlrLayershell.layer: reserve ? WlrLayer.Top : WlrLayer.Bottom
    WlrLayershell.namespace: "graphide-company-left"
    WlrLayershell.keyboardFocus: WlrKeyboardFocus.None
    color: "transparent"

    readonly property var kpi: WorkflowState.kpi
    readonly property var comms: WorkflowState.comms
    readonly property var pk: WorkflowState.pk
    readonly property var focus: WorkflowState.focus
    readonly property var ci: WorkflowState.ci

    // "ben@" for ben@graphide.com, unless two senders on the line share it.
    function senders(rows) {
        const local = rows.map(r => String(r.sender).split("@")[0]);
        return rows.map((r, i) => r.count + " " + (local.indexOf(local[i]) === local.lastIndexOf(local[i]) ? local[i] + "@" : r.sender)).join(" · ");
    }

    // A name at the left and its figure at the right, with a line of small
    // print under them, set to the right, where there is something to add.
    component Pair: ColumnLayout {
        id: pair
        property string name: ""
        property string value: ""
        property string detail: ""
        property color ink: Theme.text
        property color detailInk: Theme.grey
        Layout.fillWidth: true
        spacing: 1
        RowLayout {
            Layout.fillWidth: true
            spacing: 10
            Label { text: pair.name; color: Theme.soft; font.pixelSize: 14; Layout.fillWidth: true; Layout.alignment: Qt.AlignBaseline }
            WorkflowMono { text: pair.value; color: pair.ink; size: 12; elide: Text.ElideNone; Layout.alignment: Qt.AlignBaseline }
        }
        WorkflowMono {
            visible: text !== ""
            Layout.fillWidth: true
            text: pair.detail
            color: pair.detailInk
            size: 10
            horizontalAlignment: Text.AlignRight
            elide: Text.ElideLeft
        }
    }

    Inset {
        x: panel.column.inset.x - panel.column.x
        y: panel.layout.gutter
        width: panel.column.inset.w
        height: parent.height - 2 * panel.layout.gutter
        title: "Today"
        aside: WorkflowState.live ? WorkflowState.clock + " PT"
            : WorkflowState.receivedAt > 0 ? "feed offline, last " + WorkflowState.clock : "starting…"
        asideColor: WorkflowState.live ? Theme.muted : Theme.warning

        Flickable {
            id: scroller
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            contentWidth: width
            contentHeight: sheet.implicitHeight
            boundsBehavior: Flickable.StopAtBounds
            interactive: contentHeight > height
            Controls.ScrollBar.vertical: Controls.ScrollBar {
                policy: scroller.interactive ? Controls.ScrollBar.AsNeeded : Controls.ScrollBar.AlwaysOff
                implicitWidth: 3
                padding: 0
                background: Item {}
                contentItem: Rectangle { implicitWidth: 3; color: Theme.secondary }
            }
            ColumnLayout {
                id: sheet
                width: scroller.width - (scroller.interactive ? 8 : 0)
                // At least the viewport, so the key hint stands at the foot.
                height: Math.max(implicitHeight, scroller.height)
                spacing: 18

                // Daily KPIs: the day's count over its target, the gate, then each goal.
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 8
                    WorkflowHead { title: "Daily KPIs"; source: "xiaserver/checkin"; section: "kpi" }
                    Caption { visible: !WorkflowState.known("kpi"); text: "No KPI figures yet."; Layout.fillWidth: true }
                    Item {
                        visible: WorkflowState.known("kpi")
                        Layout.fillWidth: true
                        implicitHeight: big.implicitHeight
                        Row {
                            id: big
                            spacing: 4
                            WorkflowMono { text: String(panel.kpi.done || 0); size: 32; elide: Text.ElideNone }
                            WorkflowMono { text: "/"; size: 32; color: Theme.grey; elide: Text.ElideNone }
                            WorkflowMono { text: String(panel.kpi.target || 0); size: 32; elide: Text.ElideNone }
                        }
                        HoverHandler { cursorShape: Qt.PointingHandCursor }
                        TapHandler { onTapped: WorkflowState.openCheckin() }
                    }
                    WorkflowMono {
                        visible: WorkflowState.known("kpi")
                        Layout.fillWidth: true
                        text: (panel.kpi.percent || 0) + "% · " + WorkflowState.gateWords
                            + (WorkflowState.gate.state === "override" && WorkflowState.gate.label ? " · " + WorkflowState.gate.label + " left" : "")
                        color: WorkflowState.gateInk
                        size: 10
                    }
                    Repeater {
                        model: WorkflowState.known("kpi") ? panel.kpi.goals || [] : []
                        ColumnLayout {
                            id: goal
                            required property var modelData
                            Layout.fillWidth: true
                            Layout.topMargin: 2
                            spacing: 4
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: 8
                                Label { text: goal.modelData.name; color: Theme.soft; font.pixelSize: 14; Layout.fillWidth: true; Layout.alignment: Qt.AlignBaseline }
                                WorkflowMono {
                                    text: goal.modelData.daily.actual + " / " + goal.modelData.daily.target
                                    color: goal.modelData.share >= 1 ? Theme.bright : Theme.text
                                    size: 12
                                    elide: Text.ElideNone
                                    Layout.alignment: Qt.AlignBaseline
                                }
                                WorkflowMono {
                                    text: "wk " + goal.modelData.weekly.actual + "/" + goal.modelData.weekly.target
                                    color: Theme.grey
                                    size: 10
                                    elide: Text.ElideNone
                                    horizontalAlignment: Text.AlignRight
                                    Layout.minimumWidth: 62
                                    Layout.alignment: Qt.AlignBaseline
                                }
                            }
                            Rectangle {
                                Layout.fillWidth: true
                                implicitHeight: 2
                                color: Theme.secondary
                                Rectangle {
                                    height: parent.height
                                    width: parent.width * Math.max(0, Math.min(1, goal.modelData.share))
                                    color: Theme.accent
                                    Behavior on width { NumberAnimation { duration: Motion.move; easing.type: Easing.BezierSpline; easing.bezierCurve: Motion.arrive } }
                                }
                            }
                        }
                    }
                }

                // Outbound: what waits on Ben's approval, who answered, today's pace.
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 6
                    WorkflowHead { title: "Outbound & Comms"; source: "comms-hub-ben"; section: "comms" }
                    Caption { visible: !WorkflowState.known("comms"); text: "No outbound figures yet."; Layout.fillWidth: true }
                    Pair {
                        visible: WorkflowState.known("comms")
                        name: "Pending approval"
                        value: String(panel.comms.pendingApprovals || 0)
                        ink: (panel.comms.pendingApprovals || 0) > 0 ? Theme.warning : Theme.text
                        detail: panel.senders(panel.comms.pendingBySender || [])
                    }
                    Pair {
                        visible: WorkflowState.known("comms")
                        name: "Replies waiting"
                        value: String(panel.comms.repliesWaiting || 0)
                        ink: (panel.comms.repliesWaiting || 0) > 0 ? Theme.bright : Theme.text
                        detail: (panel.comms.repliedTotal || 0) + " replied in all"
                    }
                    Pair {
                        visible: WorkflowState.known("comms") && panel.comms.sentToday !== null && panel.comms.sentToday !== undefined
                        name: "Sent today"
                        value: String(panel.comms.sentToday || 0)
                        detail: "7d avg " + (panel.comms.sent7dAvg || 0) + "/d"
                    }
                    Repeater {
                        model: WorkflowState.known("comms") ? panel.comms.degradedSenders || [] : []
                        Pair {
                            required property var modelData
                            name: "Sender alert"
                            value: modelData.health
                            ink: Theme.error
                            detail: modelData.sender
                            detailInk: Qt.alpha(Theme.error, 0.75)
                        }
                    }
                }

                // The dose window, and what the day's attention has gone on.
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 6
                    WorkflowHead { title: "Focus & PK Window"; source: "telem-hub"; section: "pk" }
                    WorkflowPk {
                        visible: WorkflowState.known("pk") && panel.pk.active === true
                        Layout.fillWidth: true
                        pk: panel.pk
                    }
                    Pair {
                        visible: WorkflowState.known("pk")
                        name: panel.pk.label || "No dose logged today"
                        value: panel.pk.active !== true ? (panel.pk.doseCount > 0 ? "spent" : "") : panel.pk.phase
                        detail: panel.pk.active !== true ? ""
                            : panel.pk.phase === "trough" ? "past the cliff at " + panel.pk.cliffLabel
                            : "~" + WorkflowState.span(panel.pk.minutesToCliff || 0) + " to the cliff at " + panel.pk.cliffLabel
                        ink: WorkflowState.pkInk
                    }
                    Pair {
                        visible: WorkflowState.known("focus")
                        name: "Focus / Drift"
                        value: WorkflowState.span(panel.focus.focusMinutes || 0) + " / " + WorkflowState.span(panel.focus.driftMinutes || 0)
                        detail: (panel.focus.switchesPerHour || 0) + " sw/hr" + (WorkflowState.stale("focus") ? " · " + WorkflowState.note("focus") : "")
                        detailInk: WorkflowState.stale("focus") ? Theme.warning : Theme.grey
                    }
                }

                // Customer CI: one line while nothing is wrong.
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 6
                    WorkflowHead { title: "Customer CI"; source: "ci-inspect"; section: "ci" }
                    Caption { visible: !WorkflowState.known("ci"); text: "No CI snapshot yet."; Layout.fillWidth: true }
                    RowLayout {
                        visible: WorkflowState.known("ci") && panel.ci.healthy === true
                        Layout.fillWidth: true
                        spacing: 7
                        Rectangle { implicitWidth: 5; implicitHeight: 5; color: Theme.accent; Layout.alignment: Qt.AlignTop; Layout.topMargin: 5 }
                        WorkflowMono { text: panel.ci.quiet || ""; color: Theme.soft; Layout.fillWidth: true; wrapMode: Text.WordWrap; elide: Text.ElideNone }
                    }
                    Item {
                        visible: WorkflowState.known("ci") && panel.ci.healthy === false
                        Layout.fillWidth: true
                        implicitHeight: alert.implicitHeight
                        Rectangle { width: 2; height: parent.height; color: Theme.error }
                        ColumnLayout {
                            id: alert
                            x: 11
                            width: parent.width - 11
                            spacing: 3
                            Repeater {
                                model: panel.ci.alerts || []
                                WorkflowMono {
                                    required property var modelData
                                    Layout.fillWidth: true
                                    text: modelData.text + (modelData.customers && modelData.customers.length ? " · " + modelData.customers.join(", ") : "")
                                    color: Theme.error
                                    wrapMode: Text.WordWrap
                                    elide: Text.ElideNone
                                }
                            }
                            WorkflowMono { visible: text !== ""; Layout.fillWidth: true; text: panel.ci.stats || ""; color: Theme.muted; wrapMode: Text.WordWrap; elide: Text.ElideNone }
                            Action {
                                visible: Boolean(panel.ci.web)
                                Layout.topMargin: 3
                                text: "Open ci-inspect"
                                size: 12
                                onClicked: WorkflowState.openCi()
                            }
                        }
                    }
                    Repeater {
                        model: WorkflowState.known("ci") ? panel.ci.notes || [] : []
                        WorkflowMono { required property string modelData; Layout.fillWidth: true; text: modelData; color: Theme.grey; size: 10 }
                    }
                }

                // Takes the slack, so the key hint stands at the foot.
                Item { Layout.fillHeight: true }
                Rule {}
                KeyHint { keys: ["Super", "Shift", "B"]; text: "hides the widgets" }
            }
        }
    }
}
