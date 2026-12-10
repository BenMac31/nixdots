import QtQuick
import QtQuick.Controls as Controls
import QtQuick.Layouts

ColumnLayout {
    id: panel
    anchors.margins: 16
    spacing: 12

    property string owner: "ben"        // "ben" | "dan"
    property string prepMode: "plan"    // "plan" | "draft" | "none"

    function takeFocus() {
        taskInput.forceActiveFocus();
        TodoHubState.refresh(true);
    }

    function submit() {
        const text = taskInput.text.trim();
        if (!text || TodoHubState.busy) return;
        TodoHubState.addTask(text, panel.owner, panel.prepMode);
    }

    function formatDue(iso) {
        if (!iso) return "";
        const d = new Date(iso);
        if (isNaN(d.getTime())) return "";
        return Qt.formatDateTime(d, "MMM d, h:mm ap");
    }

    function t3Badge(todo) {
        const s = todo.t3_status || "";
        if (s === "ready") return "T3 Ready";
        if (s === "prepping" || s === "pending") return "Prepping...";
        if (s === "working") return "Working";
        if (s === "failed") return "T3 Failed";
        return todo.t3_thread_url ? "Open T3" : "Start T3";
    }

    Keys.onEscapePressed: Desktop.closeLauncher()

    Connections {
        target: TodoHubState
        function onCreated() {
            taskInput.text = "";
            if (panel.visible) taskInput.forceActiveFocus();
        }
    }

    Masthead {}

    // Quick-capture input line
    Controls.TextField {
        id: taskInput
        Layout.fillWidth: true
        implicitHeight: 42
        maximumLength: 300
        placeholderText: "New task... (@dan, @draft, @2pm 45m, !p0, #personal)"
        color: Theme.text
        placeholderTextColor: Theme.muted
        font { family: Theme.serif; weight: Theme.weight; pixelSize: 16 }
        leftPadding: 12
        rightPadding: 12
        selectionColor: Theme.secondary
        selectedTextColor: Theme.text
        enabled: !TodoHubState.busy
        onAccepted: panel.submit()
        background: Rectangle {
            color: Theme.sunken
            Rectangle {
                anchors { left: parent.left; right: parent.right; bottom: parent.bottom }
                height: 1
                color: taskInput.activeFocus ? Theme.text : Theme.rule
            }
        }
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

    // Filter bar for open todos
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
            text: "Both"
            active: TodoHubState.filterFounder === "all"
            onClicked: TodoHubState.setFilter("all")
        }
        Item { Layout.fillWidth: true }
        Caption {
            text: TodoHubState.loading ? "Refreshing..." : (TodoHubState.todos.length + " open")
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
                                visible: Boolean(modelData.due_at)
                                text: panel.formatDue(modelData.due_at)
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
                                text: panel.t3Badge(modelData)
                                active: modelData.t3_status === "ready"
                                onClicked: TodoHubState.openSession(modelData.id)
                            }
                            Action {
                                visible: modelData.owner !== "dan"
                                text: "-> Dan"
                                enabled: !TodoHubState.busy
                                onClicked: TodoHubState.assignDan(modelData.id)
                            }
                            Action {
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
