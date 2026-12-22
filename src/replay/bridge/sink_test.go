// Only loaded for the upstream revision containing DecisionSink.
package controller

import (
	"os"
	"testing"

	"github.com/go-logr/logr"
	"github.com/weirong-ui/kubestasis/internal/decisionsink"
)

func TestReplaySink(t *testing.T) {
	sink, err := decisionsink.Open(os.Getenv("REPLAY_SINK"), os.Getenv("REPLAY_RUN"),
		"fake-pod", os.Getenv("REPLAY_BUILD"), 256, logr.Discard())
	if err != nil {
		t.Fatal(err)
	}
	defer func() {
		stats, err := sink.Close()
		if err != nil || stats.Dropped != 0 || stats.Failed != 0 || stats.Submitted != stats.Written {
			t.Fatalf("incomplete sink output: %+v %v", stats, err)
		}
	}()
	runScenarios(t, func(r *AppReconciler) { r.DecisionSink = sink })
}
