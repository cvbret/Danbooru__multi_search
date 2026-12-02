import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

ColumnLayout {
    id: view
    required property var controller
    required property QtObject theme
    readonly property var record: controller.detail
    readonly property bool hasDetail: !!record.key
    spacing: theme.smallGap

    RowLayout {
        Layout.fillWidth: true
        ActionButton {
            objectName: "eagleTaskBack"
            visible: view.hasDetail
            text: qsTr("返回任务列表")
            onClicked: view.controller.showList()
        }
        Label {
            Layout.fillWidth: true
            text: view.hasDetail ? view.record.title : qsTr("最近的采集任务")
            textFormat: Text.PlainText; elide: Text.ElideRight
            font.bold: true; color: view.theme.text
        }
        ActionButton {
            objectName: "refreshEagleTasks"; text: qsTr("刷新")
            onClicked: view.controller.refresh()
        }
    }
    Label {
        Layout.fillWidth: true; visible: text.length > 0
        text: view.controller.errorText; textFormat: Text.PlainText
        wrapMode: Text.WrapAnywhere; color: view.theme.error
    }
    StackLayout {
        Layout.fillWidth: true; Layout.fillHeight: true
        currentIndex: view.hasDetail ? 1 : 0
        ColumnLayout {
            Label {
                Layout.fillWidth: true; visible: !list.count
                text: qsTr("暂无采集任务。"); color: view.theme.secondaryText
            }
            ListView {
                id: list; objectName: "eagleTaskList"
                Layout.fillWidth: true; Layout.fillHeight: true; clip: true; spacing: 6
                model: view.controller.tasks
                ScrollBar.vertical: ScrollBar {}
                delegate: AppControls.RowButton {
                    required property var modelData
                    objectName: "eagleTask_" + modelData.key
                    width: ListView.view.width
                    background: Rectangle {
                        color: view.theme.buttonFill(parent.hovered ? view.theme.raised : view.theme.surface)
                        border.color: parent.visualFocus ? view.theme.accent : view.theme.border
                        radius: view.theme.smallRadius
                    }
                    contentItem: ColumnLayout {
                        Label { Layout.fillWidth: true; text: modelData.title; textFormat: Text.PlainText; color: view.theme.text; font.bold: true; elide: Text.ElideRight }
                        Label { Layout.fillWidth: true; text: modelData.summary; textFormat: Text.PlainText; color: view.theme.secondaryText; wrapMode: Text.Wrap }
                    }
                    property string pressedKey: ""
                    onPressed: pressedKey = modelData.key
                    onClicked: { if (pressedKey === modelData.key) view.controller.openTask(pressedKey); pressedKey = "" }
                }
            }
            ActionButton {
                visible: view.controller.hasMore
                text: qsTr("加载更多任务"); objectName: "loadMoreEagleTasks"
                onClicked: view.controller.loadMore()
            }
        }
        ColumnLayout {
            Label {
                Layout.fillWidth: true; text: view.record.target || ""; textFormat: Text.PlainText
                wrapMode: Text.WrapAnywhere; color: view.theme.secondaryText
            }
            Label {
                Layout.fillWidth: true; text: view.record.progress || ""; textFormat: Text.PlainText
                wrapMode: Text.Wrap; color: view.theme.text; font.bold: true
            }
            Label {
                Layout.fillWidth: true; text: view.record.description || ""; textFormat: Text.PlainText
                wrapMode: Text.WrapAnywhere; color: view.theme.secondaryText
            }
            Label {
                Layout.fillWidth: true; text: view.record.reason || ""; visible: text.length > 0
                textFormat: Text.PlainText; wrapMode: Text.WrapAnywhere; color: view.theme.warning
            }
            Flow {
                Layout.fillWidth: true; spacing: 6
                Repeater {
                    model: [{key:"pause", label:qsTr("暂停")}, {key:"resume", label:qsTr("继续")},
                            {key:"retry_failed", label:qsTr("只重试失败项")}, {key:"cancel", label:qsTr("取消任务")},
                            {key:"delete", label:qsTr("删除记录")}]
                    ActionButton {
                        required property var modelData
                        objectName: "eagleTaskAction_" + modelData.key
                        text: modelData.label
                        visible: (view.record.commands || []).indexOf(modelData.key) !== -1
                        property string pressedToken: ""
                        onPressed: pressedToken = view.controller.captureAction(view.record.key, view.record.revision, modelData.key)
                        onClicked: {
                            const token = pressedToken
                            pressedToken = ""
                            if (!token) return
                            if (modelData.key === "delete") {
                                deletion.token = token
                                deletion.taskName = view.record.title
                                deletion.open()
                            } else {
                                view.controller.executeAction(token)
                            }
                        }
                    }
                }
            }
            ListView {
                objectName: "batchImportItems"
                Layout.fillWidth: true; Layout.fillHeight: true; clip: true; spacing: 6
                model: view.controller.items
                ScrollBar.vertical: ScrollBar {}
                delegate: Label {
                    required property var modelData
                    width: ListView.view.width - 12
                    wrapMode: Text.WrapAnywhere; textFormat: Text.PlainText; color: view.theme.text
                    text: modelData.text
                }
            }
        }
    }
    AppControls.Dialog {
        id: deletion; objectName: "deleteEagleTaskDialog"
        parent: Overlay.overlay; anchors.centerIn: parent
        modal: true; width: Math.min(420, parent ? parent.width - 32 : 420)
        title: qsTr("删除采集记录")
        property string token: ""
        property string taskName: ""
        onClosed: token = ""
        contentItem: ColumnLayout {
            Label {
                Layout.fillWidth: true; textFormat: Text.PlainText; wrapMode: Text.Wrap
                text: qsTr("删除“%1”的本机采集记录？下载文件和 Eagle 素材会保留。").arg(deletion.taskName)
                color: view.theme.text
            }
            RowLayout {
                ActionButton { text: qsTr("返回"); onClicked: deletion.close() }
                ActionButton {
                    objectName: "confirmDeleteEagleTask"; text: qsTr("确认删除")
                    onClicked: { view.controller.executeAction(deletion.token); deletion.close() }
                }
            }
        }
    }
    Connections {
        target: view.controller
        function onChanged() {
            if (deletion.opened && !view.controller.actionCurrent(deletion.token)) deletion.close()
        }
    }
}
