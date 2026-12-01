import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Rectangle {
    id: card
    required property var rowData
    required property string tagText
    required property bool selected
    required property int actionRevision
    property QtObject theme: AppTheme {}
    signal selectionRequested(string key, bool desired, int revision)
    signal openRequested(string key, int revision)
    color: theme.surfaceFill(theme.card)
    radius: theme.radius
    border.color: selected ? theme.accent : theme.border
    objectName: "favoriteObject_" + rowData.favoriteKey

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 16
        spacing: 12
        AppControls.Check {
            objectName: "favoriteSelect_" + card.rowData.favoriteKey
            text: qsTr("选择此项")
            checked: card.selected
            property var pressedAction: null
            onPressed: pressedAction = { "key": card.rowData.favoriteKey, "revision": card.actionRevision, "desired": !checked }
            onClicked: {
                if (pressedAction)
                    card.selectionRequested(pressedAction.key, pressedAction.desired, pressedAction.revision)
                pressedAction = null
            }
        }
        Label { text: card.rowData.typeText; color: theme.accentText; font.bold: true }
        Label {
            objectName: "favoriteObjectName_" + card.rowData.favoriteKey
            Layout.fillWidth: true
            text: card.tagText && card.rowData.displayName === card.rowData.objectKey
                  ? card.tagText : card.rowData.displayName
            textFormat: Text.PlainText
            color: theme.text
            font.pixelSize: 19
            wrapMode: Text.Wrap
        }
        Label {
            Layout.fillWidth: true
            visible: !card.tagText || card.rowData.displayName !== card.rowData.objectKey
            text: card.tagText || card.rowData.objectKey
            textFormat: Text.PlainText
            color: theme.secondaryText
            wrapMode: Text.WrapAnywhere
        }
        Item { Layout.fillHeight: true }
        ActionButton {
            objectName: "openFavoritePool_" + card.rowData.favoriteKey
            visible: card.rowData.objectType === "pool"
            text: qsTr("打开系列作品池")
            Layout.fillWidth: true
            property var pressedAction: null
            onPressed: pressedAction = {"key": card.rowData.favoriteKey, "revision": card.actionRevision}
            onClicked: { if (pressedAction) card.openRequested(pressedAction.key, pressedAction.revision); pressedAction = null }
        }
        Label {
            Layout.fillWidth: true
            text: card.rowData.objectType === "pool" ? qsTr("已保存的系列作品池信息") : qsTr("已保存的标签")
            color: theme.mutedText
            wrapMode: Text.Wrap
        }
        Label { text: card.rowData.timeText; color: theme.subtleText }
    }
}
