import QtQuick

// A figure in the workflow columns: the mono face in lining tabular figures,
// so a count holds still as it changes and columns of them read down.
Text {
    property int size: 11
    color: Theme.text
    font.family: Theme.mono
    font.pixelSize: size
    font.features: Theme.figures
    textFormat: Text.PlainText
    elide: Text.ElideRight
}
