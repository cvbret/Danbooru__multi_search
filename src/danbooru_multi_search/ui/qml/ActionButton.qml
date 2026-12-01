import QtQuick
import QtQuick.Controls

Button {
    id: control
    property QtObject theme: AppTheme {}
    property bool primary: false
    readonly property color fillColor: !enabled ? theme.raised
        : primary ? (down ? Qt.darker(theme.accent, 1.15)
                     : hovered ? Qt.lighter(theme.accent, 1.08) : theme.accent)
        : checked ? theme.selected
        : down || hovered ? theme.raised : theme.surface
    readonly property color backgroundColor: theme.buttonFill(fillColor)
    readonly property color primaryTextColor: theme.buttonText(theme.accentForeground, fillColor)
    highlighted: primary
    implicitWidth: Math.max(80, implicitContentWidth + leftPadding + rightPadding)
    implicitHeight: theme.controlHeight
    leftPadding: 16
    rightPadding: 16
    hoverEnabled: true

    contentItem: Label {
        text: control.text
        font: control.font
        color: !control.enabled ? control.theme.subtleText
                                : control.primary ? control.primaryTextColor
                                : control.checked ? control.theme.accentText
                                : control.theme.text
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
        elide: Text.ElideRight
    }

    background: Rectangle {
        radius: control.theme.smallRadius
        visible: !control.flat || control.hovered || control.down || control.checked
        color: control.backgroundColor
        border.width: control.visualFocus
                      || (control.theme.buttonBackgroundTransparency > 0 && control.down) ? 2 : 1
        border.color: control.visualFocus
                      ? (control.primary ? control.theme.text : control.theme.accent)
                      : control.theme.buttonBackgroundTransparency > 0 && control.enabled
                        ? (control.down || control.checked ? control.theme.accent
                           : control.hovered ? control.theme.borderStrong
                           : control.primary ? control.theme.accent : control.theme.border)
                        : (control.primary || control.checked) && control.enabled
                          ? control.theme.accent : control.theme.border
    }
}
