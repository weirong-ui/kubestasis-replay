package scaler

import (
	"context"
	a "github.com/weirong-ui/kubestasis/api/v1alpha1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"testing"
	"time"
)

func TestReplayPlanExamples(t *testing.T) {
	now := time.Date(2026, 12, 13, 12, 0, 0, 0, time.UTC)
	for _, tc := range []struct {
		id              string
		cur, q, p, want int32
		below, last     int
		reason          string
	}{
		{"P01", 5, -1, -1, 5, 88, -1, "no_metrics_data"},
		{"P02", 5, 1, -1, 4, 88, -1, "scale_down"},
		{"P03", 4, 3, 6, 6, -1, 10, "scale_up"},
		{"P04", 5, 1, -1, 5, 59, -1, "stabilizing"},
		{"P05", 5, 1, -1, 4, 60, -1, "scale_down"},
		{"E01", 5, 4, -1, 5, 90, -1, "hysteresis"},
		{"E02", 5, 1, -1, 5, 65, 80, "cooldown"},
		{"E03", 5, 2, -1, 4, 65, -1, "scale_down"},
		{"E04", 2, 1, -1, 1, 65, -1, "scale_down"},
		{"E05", 4, 13, -1, 10, -1, 12, "scale_up"},
	} {
		app := newApp(tc.cur, 1, 10, 120, qpsTarget(), a.MetricTarget{Type: a.MetricP99Latency, Target: "200ms"})
		app.Spec.Scaling.ScaleDownStabilizationSeconds = int32Ptr3(60)
		app.Spec.Scaling.Metrics[0].Target = "100"
		if tc.below >= 0 {
			tm := metav1.NewTime(now.Add(-time.Duration(tc.below) * time.Second))
			app.Status.BelowTargetSince = &tm
		}
		if tc.last >= 0 {
			tm := metav1.NewTime(now.Add(-time.Duration(tc.last) * time.Second))
			app.Status.LastScalingAt = &tm
		}
		src := fakeSource{vals: map[a.MetricType]fakeVal{
			a.MetricQPS: {max(tc.q, 0), tc.q >= 0}, a.MetricP99Latency: {max(tc.p, 0), tc.p >= 0},
		}}
		got := NewEngine().WithMetricsSource(src).Decide(context.Background(), app, func() time.Time { return now })
		t.Logf("%s %s %d→%d %s timer_set=%t timer=%v", tc.id, got.Action, got.FromReplicas, got.ToReplicas, got.ReasonCode, got.BelowTarget.Set, got.BelowTarget.Value)
		if got.ReasonCode != tc.reason || got.ToReplicas != tc.want {
			t.Errorf("unexpected %s", tc.id)
		}
	}
}
