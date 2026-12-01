import QtQuick
import QtQuick.Controls.Basic as Basic
import QtQuick.Controls.impl as Impl
import QtQuick.Templates as T

// window/base/button palette roles already include surface transparency in M2Main.
// Raw state colors receive the same factor here, without scaling those roles twice.
QtObject {
    component Backdrop: Rectangle {
        required property QtObject overlayTheme
        required property color shade
        property real strength: 0.5
        color: overlayTheme.surfaceFill(Color.transparent(shade, strength))
    }

    component Popup: Basic.Popup {
        id: control
        readonly property QtObject overlayTheme: AppTheme {}
        T.Overlay.modal: Backdrop { overlayTheme: control.overlayTheme; shade: control.palette.shadow }
        T.Overlay.modeless: Backdrop { overlayTheme: control.overlayTheme; shade: control.palette.shadow; strength: 0.12 }
    }

    component Dialog: Basic.Dialog {
        id: control
        readonly property QtObject overlayTheme: AppTheme {}
        T.Overlay.modal: Backdrop { overlayTheme: control.overlayTheme; shade: control.palette.shadow }
        T.Overlay.modeless: Backdrop { overlayTheme: control.overlayTheme; shade: control.palette.shadow; strength: 0.12 }
    }

    component Drawer: Basic.Drawer {
        id: control
        readonly property QtObject overlayTheme: AppTheme {}
        T.Overlay.modal: Backdrop { overlayTheme: control.overlayTheme; shade: control.palette.shadow }
        T.Overlay.modeless: Backdrop { overlayTheme: control.overlayTheme; shade: control.palette.shadow; strength: 0.12 }
    }

    component Plain: Basic.Button {
        id: control
        property QtObject theme: AppTheme {}
        readonly property color baseFill: checked || highlighted ? theme.surfaceFill(palette.dark) : palette.button
        // Color.blend creates an opaque mixed color; apply the factor after it.
        // The unpressed palette fill already has that factor and stays untouched.
        readonly property color fill: down ? theme.surfaceFill(Color.blend(baseFill, palette.mid, 0.5)) : baseFill
        Binding {
            target: control.contentItem; property: "defaultIconColor"
            when: control.enabled && control.theme.buttonBackgroundTransparency > 0
                  && control.contentItem instanceof Impl.IconLabel
            value: control.theme.buttonText(control.checked || control.highlighted ? control.palette.brightText
                    : control.flat && !control.down ? (control.visualFocus ? control.palette.highlight : control.palette.windowText)
                    : control.palette.buttonText, control.fill, true)
        }
        background: Rectangle {
            implicitWidth: 100; implicitHeight: 40
            visible: !control.flat || control.down || control.checked || control.highlighted
            color: control.fill
            border.color: control.visualFocus || (control.theme.buttonBackgroundTransparency > 0 && (control.checked || control.highlighted))
                          ? control.palette.highlight : control.palette.windowText
            border.width: control.visualFocus ? 2
                : control.theme.buttonBackgroundTransparency > 0 && (control.down || control.checked || control.highlighted || control.hovered) ? 1
                : Qt.styleHints.accessibility.contrastPreference === Qt.HighContrast ? 1 : 0
        }
    }

    component Tool: Basic.ToolButton {
        id: control
        property QtObject theme: AppTheme {}
        background: Rectangle {
            implicitWidth: 40; implicitHeight: 40
            readonly property real nativeOpacity: Qt.styleHints.accessibility.contrastPreference === Qt.HighContrast || control.down ? 1 : 0.5
            readonly property color nativeFill: control.down || control.checked || control.highlighted
                                                ? control.theme.surfaceFill(control.palette.mid) : control.palette.button
            opacity: control.theme.buttonBackgroundTransparency === 0 ? nativeOpacity : 1
            color: Qt.rgba(nativeFill.r, nativeFill.g, nativeFill.b,
                           nativeFill.a * (control.theme.buttonBackgroundTransparency === 0 ? 1 : nativeOpacity))
            border.color: control.visualFocus || (control.theme.buttonBackgroundTransparency > 0 && (control.checked || control.highlighted))
                ? control.palette.highlight
                : Qt.styleHints.accessibility.contrastPreference === Qt.HighContrast
                  ? Color.blend(control.palette.buttonText, control.palette.button, control.enabled ? 0 : 0.8)
                  : control.palette.windowText
            border.width: control.visualFocus ? 2
                : control.theme.buttonBackgroundTransparency > 0 && (control.down || control.checked || control.highlighted || control.hovered) ? 1
                : Qt.styleHints.accessibility.contrastPreference === Qt.HighContrast ? 1 : 0
        }
    }

    component Tab: Basic.TabButton {
        id: control
        property QtObject theme: AppTheme {}
        readonly property color baseFill: checked ? palette.window : theme.surfaceFill(palette.dark)
        readonly property color fill: down ? theme.surfaceFill(Color.blend(baseFill, palette.mid, 0.5)) : baseFill
        Binding {
            target: control.contentItem; property: "defaultIconColor"
            when: control.enabled && control.theme.buttonBackgroundTransparency > 0
                  && control.contentItem instanceof Impl.IconLabel
            value: control.theme.buttonText(control.checked ? control.palette.windowText : control.palette.brightText, control.fill, true)
        }
        background: Rectangle {
            implicitHeight: 40
            color: control.fill
            border.color: control.theme.buttonBackgroundTransparency > 0 && (control.checked || control.visualFocus)
                          ? control.palette.highlight : control.palette.windowText
            border.width: control.theme.buttonBackgroundTransparency > 0 && control.visualFocus ? 2
                : control.theme.buttonBackgroundTransparency > 0 && (control.checked || control.hovered || control.down) ? 1
                : Qt.styleHints.accessibility.contrastPreference === Qt.HighContrast ? 1 : 0
        }
    }

    component RowButton: Basic.ItemDelegate {
        id: control
        property QtObject theme: AppTheme {}
        readonly property color fill: Color.blend(down ? palette.midlight : palette.light, palette.highlight, visualFocus ? 0.15 : 0)
        Binding {
            target: control.contentItem; property: "color"
            when: control.enabled && control.theme.buttonBackgroundTransparency > 0
                  && control.contentItem instanceof Impl.IconLabel
            value: control.theme.buttonText(control.highlighted ? control.palette.highlightedText : control.palette.text,
                                            control.theme.surfaceFill(control.fill), true)
        }
        Binding {
            target: control.contentItem; property: "defaultIconColor"
            when: control.enabled && control.theme.buttonBackgroundTransparency > 0
                  && control.contentItem instanceof Impl.IconLabel
            value: control.theme.buttonText(control.palette.text, control.theme.surfaceFill(control.fill), true)
        }
        background: Rectangle {
            implicitWidth: 100; implicitHeight: 40
            visible: control.down || control.highlighted || control.visualFocus
            color: control.theme.surfaceFill(control.fill)
            border.color: control.highlighted || (control.theme.buttonBackgroundTransparency > 0 && control.visualFocus)
                          ? control.palette.highlight : control.palette.text
            border.width: control.theme.buttonBackgroundTransparency > 0 && control.visualFocus ? 2
                : control.theme.buttonBackgroundTransparency > 0 && (control.highlighted || control.down) ? 1
                : Qt.styleHints.accessibility.contrastPreference === Qt.HighContrast ? 1 : 0
        }
    }

    component MenuEntry: Basic.MenuItem {
        id: control
        property QtObject theme: AppTheme {}
        background: Rectangle {
            implicitWidth: 200; implicitHeight: 40
            x: 1; y: 1; width: control.width - 2; height: control.height - 2
            color: control.theme.buttonFill(control.down ? control.palette.midlight : control.highlighted ? control.palette.light : "transparent")
            border.color: control.theme.buttonBackgroundTransparency > 0 && (control.highlighted || control.visualFocus)
                          ? control.palette.highlight : control.palette.dark
            border.width: control.theme.buttonBackgroundTransparency > 0 && control.visualFocus ? 2
                : control.theme.buttonBackgroundTransparency > 0 && (control.highlighted || control.down) ? 1
                : Qt.styleHints.accessibility.contrastPreference === Qt.HighContrast && control.highlighted ? 1 : 0
        }
    }

    component Check: Basic.CheckBox {
        id: control
        property QtObject theme: AppTheme {}
        Binding {
            target: control.indicator; property: "color"
            when: control.theme.buttonBackgroundTransparency > 0
                  && control.indicator && ("color" in control.indicator)
            value: control.down ? control.theme.surfaceFill(control.palette.light) : control.palette.base
        }
        Binding {
            target: control.indicator; property: "border.color"
            when: control.theme.buttonBackgroundTransparency > 0 && control.checked
                  && control.indicator && ("border" in control.indicator)
            value: control.palette.highlight
        }
    }

    component Choice: Basic.ComboBox {
        id: control
        property QtObject theme: AppTheme {}
        delegate: RowButton {
            required property var model
            required property int index
            width: ListView.view.width
            theme: control.theme
            text: model[control.textRole]
            palette.text: control.palette.text
            palette.highlightedText: control.palette.highlightedText
            font.weight: control.currentIndex === index ? Font.DemiBold : Font.Normal
            highlighted: control.highlightedIndex === index
            hoverEnabled: control.hoverEnabled
        }
        background: Rectangle {
            implicitWidth: 140; implicitHeight: 40
            color: control.down ? control.theme.surfaceFill(control.palette.mid) : control.palette.button
            border.color: !control.editable && control.visualFocus ? control.palette.highlight : control.palette.buttonText
            border.width: !control.editable && control.visualFocus ? 2
                : Qt.styleHints.accessibility.contrastPreference === Qt.HighContrast ? 1 : 0
            visible: !control.flat || control.down
        }
    }

    component Step: Basic.SpinBox {
        id: control
        property QtObject theme: AppTheme {}
        Binding {
            target: control.up.indicator; property: "color"
            when: control.theme.buttonBackgroundTransparency > 0
            value: control.up.pressed ? control.theme.surfaceFill(control.palette.mid) : control.palette.button
        }
        Binding {
            target: control.down.indicator; property: "color"
            when: control.theme.buttonBackgroundTransparency > 0
            value: control.down.pressed ? control.theme.surfaceFill(control.palette.mid) : control.palette.button
        }
        Binding {
            target: control.up.indicator; property: "border.width"
            when: control.theme.buttonBackgroundTransparency > 0
            value: 1
        }
        Binding {
            target: control.down.indicator; property: "border.width"
            when: control.theme.buttonBackgroundTransparency > 0
            value: 1
        }
        Binding {
            target: control.up.indicator; property: "border.color"
            when: control.theme.buttonBackgroundTransparency > 0 && control.up.pressed
            value: control.palette.highlight
        }
        Binding {
            target: control.down.indicator; property: "border.color"
            when: control.theme.buttonBackgroundTransparency > 0 && control.down.pressed
            value: control.palette.highlight
        }
        background: Rectangle {
            implicitWidth: 140
            color: control.enabled ? control.palette.base : control.palette.button
            border.color: control.theme.buttonBackgroundTransparency > 0 && control.visualFocus ? control.palette.highlight
                : control.theme.buttonBackgroundTransparency > 0 ? control.theme.border
                : Qt.styleHints.accessibility.contrastPreference !== Qt.HighContrast ? control.palette.button
                : control.enabled ? control.palette.text : control.palette.mid
            border.width: control.theme.buttonBackgroundTransparency > 0 && control.visualFocus ? 2 : 1
        }
    }
}
