// This test is compiled into the fixed upstream checkout with go test -overlay.
package scaler

import (
	"context"
	"encoding/json"
	"os"
	"testing"
	"time"

	a "github.com/weirong-ui/kubestasis/api/v1alpha1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
)

type replayVote struct {
	Type   a.MetricType
	Target string
	Want   *int32
	OK     bool
	Index  int
}

type orderedReplay struct {
	t     *testing.T
	votes []replayVote
	seen  int
}

func (s *orderedReplay) DesiredReplicas(_ context.Context, _ *a.App, target a.MetricTarget, _ int32) (int32, bool) {
	if s.seen >= len(s.votes) {
		s.t.Fatal("unexpected extra vote")
	}
	v := s.votes[s.seen]
	if v.Index != s.seen || v.Type != target.Type || v.Target != target.Target || v.OK != (v.Want != nil) {
		s.t.Fatal("vote order or target mismatch")
	}
	s.seen++
	if !v.OK {
		return 0, false
	}
	return *v.Want, true
}

type replayInput struct {
	ID                                    string
	Now                                   time.Time
	Below, Last                           *time.Time
	Policy, Source                        bool
	Current, Min, Max, Window, Hysteresis int32
	Cooldown, Step                        int
	Metrics                               []a.MetricTarget
	Votes                                 []replayVote
}

func TestOfflineBatch(t *testing.T) {
	var batch []replayInput
	raw, err := os.ReadFile(os.Getenv("REPLAY_BATCH"))
	if err != nil {
		t.Fatal(err)
	}
	if err = json.Unmarshal(raw, &batch); err != nil {
		t.Fatal(err)
	}
	output := map[string]any{}
	for _, row := range batch {
		app := &a.App{}
		app.Spec.Replicas = &row.Current
		if row.Policy {
			app.Spec.Scaling = &a.ScalingPolicy{MinReplicas: row.Min, MaxReplicas: row.Max,
				CooldownSeconds: row.Cooldown, ScaleDownStabilizationSeconds: &row.Window,
				HysteresisPercent: &row.Hysteresis, ScaleDownStepPercent: row.Step, Metrics: row.Metrics}
		}
		if row.Last != nil {
			app.Status.LastScalingAt = &metav1.Time{Time: *row.Last}
		}
		if row.Below != nil {
			app.Status.BelowTargetSince = &metav1.Time{Time: *row.Below}
		}
		engine := NewEngine()
		source := &orderedReplay{t: t, votes: row.Votes}
		if row.Source {
			engine.WithMetricsSource(source)
		}
		d := engine.Decide(context.Background(), app, func() time.Time { return row.Now })
		if source.seen != len(row.Votes) {
			t.Fatalf("%s: unconsumed votes", row.ID)
		}
		op := "keep"
		if d.BelowTarget.Set {
			op = "clear"
			if d.BelowTarget.Value != nil {
				op = "set"
			}
		}
		output[row.ID] = map[string]any{"action": d.Action, "from": d.FromReplicas, "to": d.ToReplicas,
			"reason_code": d.ReasonCode, "timer_op": op, "signals": d.Signals}
	}
	data, err := json.Marshal(output)
	if err != nil {
		t.Fatal(err)
	}
	if err = os.WriteFile(os.Getenv("REPLAY_OUTPUT"), data, 0600); err != nil {
		t.Fatal(err)
	}
}
