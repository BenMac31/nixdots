import QtQuick
import QtQuick.Layouts

// The head of a part of a workflow column: what it is, in small capitals over
// a hairline, and at its right where the numbers come from. A source that is
// down or behind says so there instead, in the warning ink, with its age.
ColumnLayout {
    id: head
    property string title: ""
    property string source: ""
    // The section's name in WorkflowState, for its age; empty for none.
    property string section: ""
    readonly property string note: section !== "" ? WorkflowState.note(section) : ""
    Layout.fillWidth: true
    spacing: 3
    RowLayout {
        Layout.fillWidth: true
        spacing: 8
        Text {
            Layout.fillWidth: true
            Layout.alignment: Qt.AlignBaseline
            text: head.title.toUpperCase()
            color: Theme.muted
            font.family: Theme.serif
            font.weight: Theme.strong
            font.pixelSize: 11
            font.letterSpacing: 1.6
            textFormat: Text.PlainText
            elide: Text.ElideRight
        }
        WorkflowMono {
            Layout.alignment: Qt.AlignBaseline
            text: head.note !== "" ? head.note : head.source
            size: 10
            color: head.note !== "" ? Theme.warning : Theme.grey
        }
    }
    Rule {}
}
