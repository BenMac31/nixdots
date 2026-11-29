import QtQuick

// The lock screen's page, for logging in: the same ground, figures, field and
// caption as hyprlock (lock.nix), on the brand's unit, with the lockup where
// the brand puts it, bottom left. The inks and the face come from theme.conf.
Rectangle {
    id: root
    // The brand's unit: the short side over 60, so the page scales with the screen.
    readonly property real u: Math.min(width, height) / 60
    readonly property real hairline: Math.max(1, Math.round(u / 15))
    property int session: sessionModel.lastIndex
    property var sessions: []
    property bool failed: false
    // The login's own last words: where there is a fingerprint reader it asks
    // for a finger before the password is looked at, and says so here.
    property string notice: ""
    readonly property bool reader: config.fingerprint === "true"
    property date now: new Date()
    // The last user, as the old theme forced; the first one if there is none yet.
    readonly property string user: userModel.lastUser !== "" ? userModel.lastUser : users.count ? users.itemAt(0).name : ""

    width: 1920
    height: 1200
    color: config.page

    Timer { interval: 1000; running: true; repeat: true; onTriggered: root.now = new Date() }
    Repeater { id: users; model: userModel; delegate: Item { required property string name } }
    Repeater {
        model: sessionModel
        delegate: Item {
            required property int index
            required property string name
            Component.onCompleted: { const s = root.sessions.slice(); s[index] = name; root.sessions = s; }
        }
    }
    Connections {
        target: sddm
        // A refusal's words come first and the failure after them.
        function onInformationMessage(message) { root.notice = message; root.failed = false; }
        function onLoginFailed() { password.text = ""; root.failed = true; password.forceActiveFocus(); }
    }

    component Words: Text {
        font.family: config.face
        font.weight: Font.Medium
        font.italic: true
        font.pixelSize: 0.9 * root.u
        color: config.muted
    }
    component Act: Words {
        property var run
        color: hover.hovered ? config.text : config.muted
        HoverHandler { id: hover; cursorShape: Qt.PointingHandCursor }
        TapHandler { onTapped: parent.run() }
    }

    Text {
        x: 6 * root.u - root.u / 3
        anchors.verticalCenter: parent.verticalCenter
        anchors.verticalCenterOffset: -7 * root.u
        text: Qt.formatTime(root.now, "HH:mm")
        color: config.text
        font.family: config.face
        font.weight: Font.Medium
        font.pixelSize: 8 * root.u
        font.letterSpacing: -0.015 * 8 * root.u
        font.features: { "lnum": 1 }
    }
    Words {
        x: 6 * root.u
        anchors.verticalCenter: parent.verticalCenter
        anchors.verticalCenterOffset: -2 * root.u
        text: Qt.formatDate(root.now, "dddd d MMMM")
        font.pixelSize: 1.2 * root.u
    }

    // A hairline in the rule ink at rest, the accent while typed in, the error ink after a failure.
    Rectangle {
        id: field
        x: 6 * root.u
        anchors.verticalCenter: parent.verticalCenter
        anchors.verticalCenterOffset: 3 * root.u
        width: 14 * root.u
        height: 2 * root.u
        color: config.page
        border.width: root.hairline
        border.color: password.text.length ? config.accent : root.failed ? config.error : config.rule
        Behavior on border.color { ColorAnimation { duration: 120; easing.type: Easing.BezierSpline; easing.bezierCurve: [0.05, 0.7, 0.1, 1.0, 1.0, 1.0] } }

        Words {
            anchors.verticalCenter: parent.verticalCenter
            x: root.u / 2
            visible: !password.text.length
            text: root.reader ? "Password or fingerprint" : root.user !== "" ? "Password for " + root.user : "Password"
        }
        TextInput {
            id: password
            anchors.fill: parent
            anchors.leftMargin: root.u / 2
            anchors.rightMargin: root.u / 2
            verticalAlignment: TextInput.AlignVCenter
            echoMode: TextInput.Password
            // The face has no square, so the dots are drawn below, as hyprlock draws them.
            color: "transparent"
            selectionColor: "transparent"
            cursorVisible: false
            font.family: config.face
            font.pixelSize: root.u
            focus: true
            clip: true
            function send() { root.failed = false; root.notice = ""; sddm.login(root.user, text, root.session); }
            onTextEdited: if (root.failed) { root.failed = false; root.notice = ""; }
            Keys.onReturnPressed: send()
            Keys.onEnterPressed: send()
        }
        Row {
            readonly property real dot: Math.round(0.16 * field.height)
            x: root.u / 2
            anchors.verticalCenter: parent.verticalCenter
            spacing: 0.6 * dot
            Repeater {
                model: password.text.length
                Rectangle { width: parent.dot; height: width; color: config.text }
            }
        }
    }
    Words {
        x: 6 * root.u
        anchors.verticalCenter: parent.verticalCenter
        anchors.verticalCenterOffset: 5 * root.u
        visible: text !== ""
        text: root.notice !== "" ? root.notice : root.failed ? "The password was not accepted." : ""
        textFormat: Text.PlainText
        color: root.failed ? config.error : config.muted
    }

    Image {
        x: 6 * root.u
        anchors.bottom: parent.bottom
        anchors.bottomMargin: 6 * root.u
        height: 3 * root.u
        fillMode: Image.PreserveAspectFit
        source: "lockup.png"
        smooth: true
        mipmap: true
    }

    // Words, not icons: the session to start, and the machine's own actions.
    Row {
        anchors.right: parent.right
        anchors.rightMargin: 6 * root.u
        anchors.bottom: parent.bottom
        anchors.bottomMargin: 6 * root.u
        spacing: 1.5 * root.u
        Act {
            visible: root.sessions.length > 1
            text: root.sessions[root.session] || ""
            run: () => root.session = (root.session + 1) % root.sessions.length
        }
        Act { visible: sddm.canSuspend; text: "Suspend"; run: () => sddm.suspend() }
        Act { visible: sddm.canReboot; text: "Restart"; run: () => sddm.reboot() }
        Act { visible: sddm.canPowerOff; text: "Shut down"; run: () => sddm.powerOff() }
    }
}
