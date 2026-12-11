import QtQuick
import Quickshell

// The dose window as a line: the day's doses as one curve on a baseline, the
// peak window washed in the accent, a dashed line where the hub puts the
// cliff, and a mark where the day now stands. `pk` is WorkflowState.pk; the
// curve is a shape to read the hub's windows against, not a measurement.
Item {
    id: chart
    property var pk: ({})
    readonly property var curve: Array.isArray(pk.curve) ? pk.curve : []
    readonly property real span: Math.max(1, Number(pk.spanMin) || 300)
    readonly property real plotHeight: height - 14
    function at(minute) { return Math.max(0, Math.min(width, minute / span * width)); }
    implicitHeight: 72

    Canvas {
        id: plot
        anchors { left: parent.left; right: parent.right; top: parent.top }
        height: chart.plotHeight
        readonly property real ratio: QsWindow.window ? QsWindow.window.devicePixelRatio : 1
        readonly property var watch: [chart.pk, width, height, ratio, Theme.accent]
        onWatchChanged: requestPaint()
        onPaint: {
            const c = getContext("2d"); c.reset();
            const points = chart.curve;
            if (points.length < 2) return;
            // Hairlines on whole device pixels.
            const px = 1 / ratio, snap = v => Math.round(v * ratio) / ratio;
            const top = 9, base = height - px;
            const x = minute => minute / chart.span * width;
            const y = level => base - level * (base - top);
            const level = minute => {
                for (let i = 1; i < points.length; i++) {
                    if (minute <= points[i][0]) {
                        const a = points[i - 1], b = points[i];
                        return a[1] + (b[1] - a[1]) * (minute - a[0]) / Math.max(1e-6, b[0] - a[0]);
                    }
                }
                return points[points.length - 1][1];
            };
            // The peak window, washed.
            const from = Number(chart.pk.peakStartMin), to = Number(chart.pk.cliffMin);
            if (isFinite(from) && isFinite(to) && to > from) {
                c.beginPath();
                c.moveTo(x(from), base);
                for (let m = from; m < to; m += 3) c.lineTo(x(m), y(level(m)));
                c.lineTo(x(to), y(level(to)));
                c.lineTo(x(to), base);
                c.closePath();
                c.fillStyle = Qt.alpha(Theme.accent, 0.16);
                c.fill();
            }
            c.fillStyle = Theme.rule;
            c.fillRect(0, snap(base), width, px);
            c.beginPath();
            points.forEach((p, i) => { if (i === 0) c.moveTo(x(p[0]), y(p[1])); else c.lineTo(x(p[0]), y(p[1])); });
            c.strokeStyle = Theme.accentSoft;
            c.lineWidth = 1.2;
            c.lineJoin = "round";
            c.stroke();
            // The cliff: dashes two device pixels on, two off.
            if (isFinite(to)) {
                c.fillStyle = Theme.warning;
                const dash = 2 * px, cx = snap(x(to));
                for (let d = 2; d < base; d += 2 * dash) c.fillRect(cx, d, px, Math.min(dash, base - d));
            }
            const now = Number(chart.pk.nowMin);
            if (isFinite(now) && now >= 0 && now <= chart.span) {
                const nx = snap(x(now)), ny = snap(y(level(now)));
                c.fillStyle = Theme.bright;
                c.fillRect(nx, ny, px, base - ny);
                c.fillRect(nx - 2.5, ny - 2.5, 5, 5);
            }
        }
    }
    // The scale, under the baseline: when the first dose went in, now, the cliff, the end.
    WorkflowMono { x: 0; y: chart.plotHeight + 2; size: 9; color: Theme.grey; text: chart.pk.startLabel || "" }
    WorkflowMono {
        id: cliffLabel
        visible: chart.curve.length > 1
        x: Math.max(0, Math.min(chart.width - width, chart.at(Number(chart.pk.cliffMin) || 0) - width / 2))
        y: chart.plotHeight + 2
        size: 9
        color: Theme.warning
        text: chart.pk.cliffLabel || ""
    }
    WorkflowMono {
        readonly property real want: chart.at(Number(chart.pk.nowMin) || 0) - width / 2
        // Hidden where it would lie over the cliff's time.
        visible: chart.curve.length > 1 && (want + width + 4 < cliffLabel.x || want > cliffLabel.x + cliffLabel.width + 4)
        x: Math.max(0, Math.min(chart.width - width, want))
        y: chart.plotHeight + 2
        size: 9
        color: Theme.bright
        text: "now"
    }
    WorkflowMono {
        visible: x > cliffLabel.x + cliffLabel.width + 6
        x: chart.width - width
        y: chart.plotHeight + 2
        size: 9
        color: Theme.grey
        text: "+" + Math.round(chart.span / 60) + "h"
    }
    WorkflowMono {
        visible: chart.curve.length > 1
        x: Math.min(chart.width - width, chart.at(Number(chart.pk.cliffMin) || 0) + 4)
        y: 0
        size: 9
        color: Theme.warning
        text: "T_cliff"
    }
}
