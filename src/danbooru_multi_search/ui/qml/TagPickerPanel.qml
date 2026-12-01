import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

AppControls.Dialog {
    id: library
    objectName: "tagLibrary"
    required property QtObject theme
    required property var picker
    parent: Overlay.overlay
    anchors.centerIn: parent
    width: Math.min(1120, parent ? parent.width - 32 : 1000)
    height: Math.min(760, parent ? parent.height - 32 : 660)
    modal: true
    padding: 20
    title: qsTr("标签库")
    onAboutToShow: picker.resumeLookup()
    onAboutToHide: picker.stopLookup()
    background: Rectangle { color: theme.surfaceFill(theme.panel); border.color: theme.borderStrong; radius: theme.radius }

    contentItem: ColumnLayout {
        spacing: 10
        Flow {
            Layout.fillWidth: true
            spacing: 6
            Repeater {
                model: [{key: "general", name: qsTr("普通标签")}, {key: "all_ages", name: qsTr("全年龄")},
                        {key: "adult", name: qsTr("R18 成人向")}, {key: "copyright", name: qsTr("系列名称")},
                        {key: "character", name: qsTr("角色名称")}, {key: "artist", name: qsTr("画师")},
                        {key: "favorites", name: qsTr("已收藏")}]
                ActionButton {
                    required property var modelData
                    objectName: "tagSection_" + modelData.key
                    checked: picker.section === modelData.key
                    text: modelData.name
                    onClicked: picker.setSection(modelData.key)
                }
            }
        }
        RowLayout {
            Layout.fillWidth: true
            TextField {
                objectName: "tagPickerFilter"; Layout.fillWidth: true
                text: picker.searchText; placeholderText: qsTr("在当前分类中筛选标签或中文译名")
                onTextEdited: picker.setSearchText(text)
            }
            Label { text: qsTr("手动加入查询条件"); color: theme.secondaryText }
            AppControls.Choice {
                id: groupMode; objectName: "tagGroupMode"
                textRole: "label"; valueRole: "key"
                model: [{key: "all", label: qsTr("全部包含")}, {key: "any", label: qsTr("包含任一")},
                        {key: "exclude", label: qsTr("排除")}]
            }
        }
        Label {
            objectName: "tagPickerSource"; Layout.fillWidth: true
            text: picker.sourceText; color: theme.secondaryText
            wrapMode: Text.Wrap; textFormat: Text.PlainText
        }
        Label {
            Layout.fillWidth: true; visible: !picker.simpleEditable
            text: qsTr("当前手写条件需要在高级编辑器中修改。")
            wrapMode: Text.Wrap; color: theme.warning
        }
        GridView {
            id: choices
            objectName: "tagPickerRows"
            Layout.fillWidth: true; Layout.fillHeight: true
            clip: true; model: picker.rows
            property string viewKey: picker.section + "\n" + picker.searchText
            property real savedY: 0
            cellWidth: width / Math.max(1, Math.floor(width / 242))
            cellHeight: 80
            boundsBehavior: Flickable.StopAtBounds
            onViewKeyChanged: { savedY = 0; positionViewAtBeginning() }
            onMovementEnded: savedY = contentY - originY
            onModelChanged: {
                const key = viewKey
                Qt.callLater(function() {
                    if (choices.viewKey === key && !choices.moving)
                        choices.contentY = choices.originY + Math.max(0, Math.min(choices.savedY, choices.contentHeight - choices.height))
                })
            }
            ScrollBar.vertical: ScrollBar {
                onPressedChanged: if (!pressed) choices.savedY = choices.contentY - choices.originY
            }
            delegate: Item {
                id: choice
                required property var modelData
                width: choices.cellWidth; height: choices.cellHeight
                Rectangle {
                    anchors.fill: parent; anchors.margins: 3
                    color: theme.buttonFill(choice.modelData.selected ? theme.selected : theme.card)
                    border.color: choice.modelData.selected ? theme.accent : theme.border
                    radius: theme.smallRadius
                    RowLayout {
                        anchors.fill: parent; anchors.margins: 4; spacing: 1
                        AppControls.RowButton {
                            id: selectTag
                            objectName: "chooseTag_" + choice.modelData.key
                            Layout.fillWidth: true; Layout.fillHeight: true; Layout.minimumWidth: 0
                            text: choice.modelData.displayText
                            enabled: picker.simpleEditable
                            Accessible.name: (choice.modelData.selected ? qsTr("已加入搜索 ") : qsTr("加入搜索 ")) + text
                            contentItem: Column {
                                spacing: 2
                                Label {
                                    width: parent.width; textFormat: Text.PlainText; wrapMode: Text.WrapAnywhere
                                    maximumLineCount: 2; elide: Text.ElideRight
                                    text: (choice.modelData.selected ? "✓ " : "") + selectTag.text
                                    color: choice.modelData.selected ? theme.accentText : theme.text
                                }
                                Label {
                                    id: aliases; objectName: "tagAliases_" + choice.modelData.key
                                    width: parent.width; elide: Text.ElideRight; textFormat: Text.PlainText
                                    visible: text.length > 0; color: theme.mutedText; font.pixelSize: 11
                                    text: {
                                        const row = choice.modelData
                                        const parts = []
                                        if (row.source === "local") parts.push(qsTr("本地 CSV"))
                                        if (row.source === "gallery") parts.push(qsTr("当前画廊"))
                                        if (row.source === "favorite" && picker.section !== "favorites") parts.push(qsTr("本机收藏"))
                                        if (row.aliasDisplayText) parts.push(qsTr("站点别名：%1").arg(row.aliasDisplayText))
                                        return parts.join(" · ")
                                    }
                                }
                            }
                            background: Rectangle {
                                color: selectTag.hovered ? theme.buttonFill(theme.raised) : "transparent"
                                border.width: selectTag.visualFocus ? 2 : 0
                                border.color: theme.accent
                                radius: theme.smallRadius
                            }
                            ToolTip.visible: hovered
                            ToolTip.text: aliases.text ? text + "\n" + aliases.text : text
                            property var pressedAction: null
                            onPressed: {
                                choices.savedY = choices.contentY - choices.originY
                                pressedAction = {key: choice.modelData.name, group: groupMode.currentValue}
                            }
                            onClicked: if (pressedAction && pressedAction.key === choice.modelData.name) picker.toggleTag(pressedAction.key, pressedAction.group)
                        }
                        AppControls.Tool {
                            objectName: "starTag_" + choice.modelData.key
                            text: choice.modelData.favorite ? "★" : "☆"
                            Accessible.name: (choice.modelData.favorite ? qsTr("取消收藏 ") : qsTr("收藏 ")) + choice.modelData.displayText
                            property var pressedAction: null
                            onPressed: {
                                choices.savedY = choices.contentY - choices.originY
                                pressedAction = {key: choice.modelData.name, desired: !choice.modelData.favorite}
                            }
                            onClicked: if (pressedAction && pressedAction.key === choice.modelData.name) picker.setFavorite(pressedAction.key, pressedAction.desired)
                        }
                    }
                }
            }
            Label {
                anchors.centerIn: parent; visible: choices.count === 0
                color: theme.secondaryText
                text: picker.lookupBusy ? qsTr("正在加载标签…")
                      : picker.section === "favorites" ? qsTr("暂无符合条件的收藏标签") : qsTr("暂无符合条件的标签")
            }
        }
        Label {
            Layout.fillWidth: true; visible: picker.noticeText.length > 0
            text: picker.noticeText; textFormat: Text.PlainText; wrapMode: Text.Wrap; color: theme.warning
        }
        RowLayout {
            Layout.fillWidth: true
            ActionButton {
                objectName: "moreLibraryTags"; visible: picker.hasMore; enabled: !picker.lookupBusy
                text: qsTr("更多标签")
                onClicked: { choices.savedY = choices.contentY - choices.originY; picker.showMore() }
            }
            ActionButton {
                objectName: "extendRatingTags"; visible: picker.section === "all_ages" || picker.section === "adult"
                enabled: picker.canExtendRating; text: qsTr("从站点补充标签")
                onClicked: { choices.savedY = 0; choices.positionViewAtBeginning(); picker.extendRating() }
            }
            ActionButton { objectName: "retryTagLookup"; visible: picker.canRetryLookup; text: qsTr("重新加载"); onClicked: picker.retryLookup() }
            Item { Layout.fillWidth: true }
            Label { text: qsTr("已选 %1 个标签").arg(picker.selectedRows.length); color: theme.secondaryText }
            ActionButton {
                objectName: "closeTagLibrary"; text: qsTr("完成"); primary: true
                onClicked: library.close()
            }
        }
    }
}
