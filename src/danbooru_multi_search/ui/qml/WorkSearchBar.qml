import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

ColumnLayout {
    id: bar
    required property var controller
    required property var picker
    required property QtObject theme
    signal libraryRequested()
    property string highlightedName: ""
    readonly property var matches: input.activeFocus && !input.inputMethodComposing
        && picker.suggestionText === input.text ? picker.suggestionRows : []
    spacing: 6

    function closeMatches() {
        highlightedName = ""
        picker.stopSuggestions()
    }
    function searchWord(word) {
        if (input.inputMethodComposing)
            return
        closeMatches()
        if (word.trim().length) {
            picker.setRawQueryText(word)
            picker.searchRawQuery(word)
        }
        else if (controller.canExecuteStandard)
            controller.executeStandard()
    }
    function moveHighlight(direction) {
        if (!matches.length) return
        const current = matches.findIndex(row => row.name === highlightedName)
        const next = Math.max(-1, Math.min(matches.length - 1, current + direction))
        highlightedName = next < 0 ? "" : matches[next].name
        if (next >= 0) candidates.positionViewAtIndex(next, ListView.Contain)
    }
    function acceptMatch(name, source) {
        if (source === input.text && matches.some(row => row.name === name))
            searchWord(name)
    }

    RowLayout {
        Layout.fillWidth: true
        spacing: 8
        TextField {
            id: input
            objectName: "workSearchInput"
            Layout.fillWidth: true
            Layout.minimumWidth: 80
            implicitHeight: 44
            placeholderText: qsTr("输入搜索词，按回车搜索原词")
            Accessible.name: qsTr("作品搜索词")
            selectByMouse: true
            text: picker.rawQueryText
            onTextEdited: {
                bar.highlightedName = ""
                picker.setRawQueryText(text)
                if (!inputMethodComposing) picker.setSuggestionText(text)
            }
            onActiveFocusChanged: {
                if (activeFocus && text.length && !inputMethodComposing) picker.setSuggestionText(text)
                else if (!activeFocus) bar.closeMatches()
            }
            onInputMethodComposingChanged: {
                if (inputMethodComposing) bar.closeMatches()
                else if (activeFocus) picker.setSuggestionText(text)
            }
            Keys.onPressed: function(event) {
                if (inputMethodComposing) return
                if ((event.key === Qt.Key_Down || event.key === Qt.Key_Up) && bar.matches.length) {
                    bar.moveHighlight(event.key === Qt.Key_Down ? 1 : -1)
                    event.accepted = true
                    return
                }
                if (event.key === Qt.Key_Escape && bar.matches.length) {
                    bar.closeMatches()
                    event.accepted = true
                    return
                }
                if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter) {
                    if (bar.highlightedName && bar.matches.some(row => row.name === bar.highlightedName))
                        bar.acceptMatch(bar.highlightedName, text)
                    else
                        bar.searchWord(text)
                    event.accepted = true
                }
            }
        }
        ActionButton {
            objectName: "searchButton"; primary: true
            text: qsTr("搜索作品")
            Accessible.name: qsTr("按输入原词搜索作品")
            enabled: !input.inputMethodComposing && (input.text.trim().length > 0 || controller.canExecuteStandard)
            onClicked: bar.searchWord(input.text)
        }
        ActionButton {
            objectName: "openTagLibraryButton"
            text: qsTr("标签库")
            onClicked: { bar.closeMatches(); bar.libraryRequested() }
        }
    }
    ColumnLayout {
        Layout.fillWidth: true
        spacing: 2
        visible: bar.matches.length > 0
        Label { text: qsTr("相似标签 · 点击按该标签搜索"); color: theme.secondaryText; font.pixelSize: 12 }
        ListView {
            id: candidates
            objectName: "similarTagList"
            model: bar.matches
            Layout.fillWidth: true; Layout.preferredHeight: Math.min(136, count * 34)
            clip: true
            ScrollBar.vertical: ScrollBar {}
            delegate: AppControls.RowButton {
                id: candidate
                required property var modelData
                objectName: "similarTag_" + modelData.name
                width: ListView.view.width; height: 34
                focusPolicy: Qt.NoFocus
                text: modelData.displayText
                highlighted: bar.highlightedName === modelData.name
                Accessible.name: qsTr("按标签搜索 ") + text
                contentItem: RowLayout {
                    Label {
                        Layout.fillWidth: true; Layout.minimumWidth: 0
                        text: candidate.text; textFormat: Text.PlainText; color: theme.text
                        elide: Text.ElideRight
                    }
                    Label { text: candidate.modelData.categoryText; color: theme.secondaryText; font.pixelSize: 12 }
                }
                property var pressedAction: null
                onPressed: pressedAction = {name: modelData.name, source: input.text}
                onClicked: if (pressedAction && pressedAction.name === modelData.name)
                               bar.acceptMatch(pressedAction.name, pressedAction.source)
            }
        }
    }
    Label {
        objectName: "workSearchFeedback"
        Layout.fillWidth: true; visible: text.length > 0
        text: picker.rawQueryNotice || (input.activeFocus && picker.suggestionText === input.text
              && picker.suggestionError ? qsTr("相似标签暂不可用，仍可按原词搜索。") : "")
        textFormat: Text.PlainText
        wrapMode: Text.Wrap; color: theme.secondaryText
    }
    RowLayout {
        Layout.fillWidth: true
        visible: picker.selectedRows.length > 0
        Label { text: qsTr("已选 %1").arg(picker.selectedRows.length); color: theme.secondaryText }
        ListView {
            Layout.fillWidth: true; Layout.preferredHeight: 38
            orientation: ListView.Horizontal; spacing: 4; clip: true
            model: picker.selectedRows
            ScrollBar.horizontal: ScrollBar {}
            delegate: ActionButton {
                required property var modelData
                objectName: "selectedTag_" + modelData.key
                text: (modelData.group === "exclude" ? qsTr("排除 ") : modelData.group === "any" ? qsTr("任一 ") : "") + modelData.displayText + "  ×"
                Accessible.name: qsTr("移除 ") + modelData.displayText
                property string pressedName: ""
                onPressed: pressedName = modelData.name
                onClicked: if (pressedName === modelData.name) picker.removeTag(pressedName)
            }
        }
    }
}
