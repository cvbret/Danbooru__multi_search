import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

ColumnLayout {
    id: panel
    required property QtObject theme
    required property var picker
    required property string group
    property bool initialized: false
    spacing: 6
    Component.onCompleted: {
        initialized = true
        if (visible) picker.resumeLookup()
    }
    onVisibleChanged: {
        if (initialized && picker) {
            if (visible) picker.resumeLookup()
            else picker.stopLookup()
        }
    }

    RowLayout {
        Layout.fillWidth: true
        ActionButton {
            objectName: "pickTagsTab"; Layout.fillWidth: true
            text: qsTr("选择标签"); checked: picker.category !== "favorites"
            onClicked: picker.setCategory(catalog.currentValue || "general")
        }
        ActionButton {
            objectName: "favoriteTagsTab"; Layout.fillWidth: true
            text: qsTr("已收藏标签"); checked: picker.category === "favorites"
            onClicked: picker.setCategory("favorites")
        }
    }
    RowLayout {
        Layout.fillWidth: true
        TextField {
            objectName: "tagPickerFilter"; Layout.fillWidth: true; Layout.minimumWidth: 0
            text: picker.searchText; placeholderText: qsTr("搜索标签或中文译名")
            onTextEdited: picker.setSearchText(text)
        }
        ComboBox {
            id: catalog; objectName: "tagPickerCategory"; visible: picker.category !== "favorites"
            textRole: "label"; valueRole: "key"
            model: [{key:"general",label:qsTr("普通")},{key:"artist",label:qsTr("画师")},
                    {key:"character",label:qsTr("角色")},{key:"copyright",label:qsTr("作品系列")}]
            currentIndex: Math.max(0, model.findIndex(row => row.key === picker.category))
            onActivated: picker.setCategory(currentValue)
        }
    }
    RowLayout {
        Layout.fillWidth: true
        visible: picker.category === "general"
        Label { text: qsTr("标签范围"); color: theme.secondaryText }
        ComboBox {
            objectName: "tagPickerScope"
            Layout.fillWidth: true
            textRole: "label"; valueRole: "key"
            model: [{key: "all", label: qsTr("全部标签")},
                    {key: "general", label: qsTr("全年龄作品用过")},
                    {key: "adult", label: qsTr("成人向作品用过")}]
            currentIndex: Math.max(0, model.findIndex(row => row.key === picker.scope))
            onActivated: picker.setScope(currentValue)
        }
    }
    Label {
        objectName: "tagPickerSource"; Layout.fillWidth: true
        visible: text.length > 0
        text: picker.sourceText; color: theme.mutedText; font.pixelSize: 12
        wrapMode: Text.Wrap; textFormat: Text.PlainText
    }
    ListView {
        id: choices; objectName: "tagPickerRows"
        Layout.fillWidth: true; Layout.preferredHeight: Math.min(200, Math.max(48, contentHeight))
        clip: true; spacing: 2; model: picker.rows
        ScrollBar.vertical: ScrollBar {}
        delegate: RowLayout {
            id: choice
            required property var modelData
            width: choices.width; spacing: 4
            ItemDelegate {
                objectName: "chooseTag_" + choice.modelData.key
                Layout.fillWidth: true; Layout.minimumWidth: 0
                enabled: picker.simpleEditable
                highlighted: choice.modelData.selected
                text: choice.modelData.displayText
                implicitHeight: Math.max(44, implicitContentHeight + topPadding + bottomPadding)
                contentItem: Column {
                    Label {
                        width: parent.width; wrapMode: Text.WrapAnywhere; textFormat: Text.PlainText
                        color: choice.modelData.selected ? theme.accentText : theme.text
                        text: (choice.modelData.selected ? "✓  " : "") + choice.modelData.displayText
                    }
                    Label {
                        id: aliases
                        objectName: "tagAliases_" + choice.modelData.key
                        width: parent.width; elide: Text.ElideRight; textFormat: Text.PlainText
                        visible: text.length > 0; color: theme.mutedText; font.pixelSize: 11
                        text: {
                            const row = choice.modelData
                            const details = []
                            if (row.source === "local") details.push(qsTr("本地 CSV"))
                            if (row.source === "gallery") details.push(qsTr("当前画廊"))
                            if (row.source === "favorite" && picker.category !== "favorites")
                                details.push(qsTr("本机收藏"))
                            if (row.aliasDisplayText) details.push(qsTr("站点别名：%1").arg(row.aliasDisplayText))
                            return details.join(" · ")
                        }
                    }
                }
                ToolTip.visible: hovered && aliases.truncated
                ToolTip.text: aliases.text
                property var pressedAction: null
                onPressed: pressedAction = {name: choice.modelData.name, group: panel.group}
                onClicked: if (pressedAction && pressedAction.name === choice.modelData.name) picker.toggleTag(pressedAction.name, pressedAction.group)
            }
            ToolButton {
                objectName: "starTag_" + choice.modelData.key
                text: choice.modelData.favorite ? "★" : "☆"
                Accessible.name: (choice.modelData.favorite ? qsTr("取消收藏 ") : qsTr("收藏 ")) + choice.modelData.displayText
                property var pressedAction: null
                onPressed: pressedAction = {name: choice.modelData.name, desired: !choice.modelData.favorite}
                onClicked: if (pressedAction && pressedAction.name === choice.modelData.name) picker.setFavorite(pressedAction.name, pressedAction.desired)
            }
        }
        Label {
            anchors.centerIn: parent; visible: !choices.count; color: theme.mutedText
            text: picker.lookupBusy ? qsTr("正在搜索站点标签…")
                                    : picker.category === "favorites" ? qsTr("没有符合条件的收藏标签") : qsTr("没有符合条件的标签")
        }
    }
    ActionButton { visible: picker.hasMore; text: qsTr("更多标签"); flat: true; onClicked: picker.showMore() }
    Label { Layout.fillWidth: true; visible: picker.noticeText.length > 0; text: picker.noticeText; wrapMode: Text.Wrap; color: theme.warning }
    ActionButton { objectName: "retryTagLookup"; visible: picker.canRetryLookup; text: qsTr("重新加载站点标签"); onClicked: picker.retryLookup() }
    Flow {
        Layout.fillWidth: true; visible: picker.selectedRows.length > 0; spacing: 4
        Repeater {
            model: picker.selectedRows
            ActionButton {
                id: chip
                required property var modelData
                objectName: "selectedTag_" + modelData.key
                width: Math.min(implicitWidth, parent.width); flat: true
                text: (modelData.group === "exclude" ? qsTr("排除 ") : modelData.group === "any" ? qsTr("任一 ") : "") + modelData.displayText + "  ×"
                Accessible.name: qsTr("移除 ") + modelData.displayText
                implicitHeight: Math.max(theme.controlHeight, implicitContentHeight + topPadding + bottomPadding)
                contentItem: Label {
                    text: chip.text; color: theme.text; textFormat: Text.PlainText; wrapMode: Text.WrapAnywhere
                    horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter
                }
                property string pressedName: ""
                onPressed: pressedName = modelData.name
                onClicked: if (pressedName === modelData.name) picker.removeTag(pressedName)
            }
        }
    }
}
