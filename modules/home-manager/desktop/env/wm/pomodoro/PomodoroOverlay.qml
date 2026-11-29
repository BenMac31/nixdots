import QtQuick
import Quickshell
import Quickshell.Wayland

// The focus timer over everything, in the corner the to-do column ends in:
// a small inset that says the phase as a word and the time left as a
// figure, as the bar says an instrument, with the time gone as a hairline
// under them, in the accent only while it runs.
PanelWindow {
    id: overlay
    readonly property var timer: PomodoroState.state
    readonly property real gone: timer.total > 0 ? Math.max(0, Math.min(1, 1 - timer.remaining / timer.total)) : 0
    visible: Desktop.pomodoroEnabled
    anchors { right: true; bottom: true }
    margins { right: PlateState.layout.gutter; bottom: PlateState.layout.gutter }
    exclusionMode: ExclusionMode.Ignore
    WlrLayershell.layer: WlrLayer.Overlay
    WlrLayershell.namespace: "graphide-pomodoro"
    WlrLayershell.keyboardFocus: WlrKeyboardFocus.None
    implicitWidth: Math.max(152, reading.implicitWidth + 24)
    implicitHeight: 34
    color: "transparent"

    NeatLine { anchors.fill: parent }
    Action {
        anchors { fill: parent; margins: 1 }
        bordered: false
        tip: "Pomodoro. Click to manage, right-click to start or pause."
        onClicked: Desktop.toggleLauncher("pomodoro")
        onRightClicked: PomodoroState.send({action: "toggle"})
        Row {
            id: reading
            anchors.centerIn: parent
            spacing: 5
            Caption { anchors.baseline: clock.baseline; text: overlay.timer.label.toLowerCase(); wrapMode: Text.NoWrap }
            Figure { id: clock; text: PomodoroState.clock; size: 16; elide: Text.ElideNone }
            Caption { anchors.baseline: clock.baseline; visible: !overlay.timer.running; text: "paused"; wrapMode: Text.NoWrap }
        }
    }
    Rectangle {
        anchors { left: parent.left; bottom: parent.bottom; leftMargin: 1; bottomMargin: 1 }
        width: (parent.width - 2) * overlay.gone
        height: 2
        color: overlay.timer.running ? Theme.accent : Theme.grey
    }
}
