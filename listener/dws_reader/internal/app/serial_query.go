// Called only by the single-threaded private pipe loop.
// Each new call must get a live audit sink. Let Execute close/flush it as usual.
package app

import (
	"github.com/DingTalk-Real-AI/dingtalk-workspace-cli/internal/audit"
	"sync"
)

func ExecuteSerialQuery() int {
	CloseAuditSink()
	sharedAuditSink = nil
	auditSinkOnce = sync.Once{}
	auditCloseOnce = sync.Once{}
	sink := setupAuditSink()
	if _, disabled := sink.(audit.NopSink); disabled {
		return 6
	}
	defer CloseAuditSink()
	return Execute()
}
