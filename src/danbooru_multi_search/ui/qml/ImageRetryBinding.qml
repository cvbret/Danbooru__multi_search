import QtQuick

QtObject {
    id: binding
    required property var policy
    property int ticket: 0
    property int roundSeen: 0
    property string source: ""
    property string message: ""
    signal reload()
    signal stopped()

    function reset() {
        const previous = ticket
        ticket = 0
        roundSeen = 0
        source = ""
        message = ""
        if (previous && policy) policy.releaseImageRetry(previous)
    }
    function startRound(id, round, retrySource) {
        if (ticket !== id || round <= roundSeen) return
        roundSeen = round
        source = retrySource
        message = qsTr("正在重试图片（%1/3）").arg(round)
        reload()
    }
    function failure(url, generation) {
        const action = policy.decodeFailureActionForGeneration(url, policy.finalUrlFor(url), generation)
        if (action !== "transient") {
            reset()
            return action
        }
        const next = policy.waitForImageRetry(url, generation, ticket, roundSeen)
        if (!next.ticket) {
            reset()
            return "failed"
        }
        ticket = next.ticket
        message = next.message
        if (next.source) Qt.callLater(function() { binding.startRound(next.ticket, next.round, next.source) })
        return "waiting"
    }
    property Connections observer: Connections {
        target: binding.ticket ? binding.policy : null
        function onRetryDue(ticket, round, source) { binding.startRound(ticket, round, source) }
        function onRetryStopped(ticket) {
            if (binding.ticket !== ticket) return
            binding.reset()
            binding.stopped()
        }
    }
    Component.onDestruction: reset()
}
