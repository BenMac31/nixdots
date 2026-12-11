import QtQuick

// What a row is, as a word in a hairline box: FIRE, KPI, T3 READY. The ink
// carries the weight; the box is never filled.
Rectangle {
    id: badge
    property string text: ""
    // "teal", "warn", "err", or plain.
    property string tone: ""
    readonly property color ink: tone === "teal" ? Theme.bright : tone === "warn" ? Theme.warning : tone === "err" ? Theme.error : Theme.muted
    readonly property color line: tone === "teal" ? Theme.accent : tone === "" ? Theme.rule : Qt.alpha(ink, 0.5)
    implicitWidth: word.implicitWidth + 10
    implicitHeight: 16
    color: "transparent"
    Outline { color: badge.line }
    WorkflowMono {
        id: word
        anchors.centerIn: parent
        text: badge.text
        size: 9
        color: badge.ink
        font.letterSpacing: 0.4
    }
}
