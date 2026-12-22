// Test-only observations of the pinned Reconcile path using a fake client.
// No controller code from this package is installed or run outside go test.
package controller

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"os"
	"reflect"
	"testing"
	"time"

	a "github.com/weirong-ui/kubestasis/api/v1alpha1"
	"github.com/weirong-ui/kubestasis/internal/scaler"
	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/controller-runtime/pkg/client/fake"
	"sigs.k8s.io/controller-runtime/pkg/client/interceptor"
)

// captureRound is scoped to one Reconcile. The source is read once per target.
type captureRound struct {
	input, decision map[string]any
	votes           []map[string]any
	writes          map[string]string
	queries         int
	reads           int
	versions        map[string]string
	observe         bool
	scenario        string
}

func (r *captureRound) DesiredReplicas(_ context.Context, _ *a.App, target a.MetricTarget, _ int32) (int32, bool) {
	index := r.queries
	r.queries++
	want, ok := int32(6), true
	if r.scenario == "decline" || r.scenario == "timer" || r.scenario == "timer-failure" {
		want = 1
	}
	if r.scenario == "abstain" || index == 1 {
		ok = false
	}
	if r.observe {
		var value any
		if ok {
			value = want
		}
		r.votes = append(r.votes, map[string]any{"type": target.Type, "target": target.Target, "index": index, "want": value, "ok": ok})
	}
	return want, ok
}

func replayTime(x *metav1.Time) any {
	if x == nil {
		return nil
	}
	return x.UTC().Format(time.RFC3339Nano)
}

// The only replaced expression in the temporary controller overlay is the Decide call.
// The engine still runs once on the same app and the same ordered source.
func (r *captureRound) decide(ctx context.Context, s *scaler.Engine, app *a.App) scaler.Decision {
	if !r.observe {
		return s.Decide(ctx, app, captureClock)
	}
	p := app.Spec.Scaling
	in := map[string]any{
		"current": *app.Spec.Replicas, "has_source": r.scenario != "no-source", "has_policy": p != nil,
		"below_target_since": replayTime(app.Status.BelowTargetSince), "last_scaling_at": replayTime(app.Status.LastScalingAt),
	}
	if p != nil {
		in["min"], in["max"], in["cooldown_s"] = p.MinReplicas, p.MaxReplicas, p.CooldownSeconds
		in["hysteresis_pct"], in["step_pct"], in["window_s"] = p.Hysteresis(), p.ScaleDownStep(), p.StabilizationSeconds()
		var metrics []map[string]any
		for _, m := range p.Metrics {
			metrics = append(metrics, map[string]any{"type": m.Type, "target": m.Target})
		}
		in["metrics"] = metrics
	}
	r.input = in
	d := s.Decide(ctx, app, captureClock)
	op := "keep"
	if d.BelowTarget.Set {
		op = "clear"
		if d.BelowTarget.Value != nil {
			op = "set"
		}
	}
	r.decision = map[string]any{"action": d.Action, "to": d.ToReplicas, "timer_op": op, "reason_code": d.ReasonCode, "signals": d.Signals}
	return d
}

func captureClock() time.Time { return time.Date(2026, 12, 13, 12, 0, 0, 123456789, time.UTC) }

type outcome struct {
	Replicas, Desired         int32
	Failed, Prewritten, Timer bool
	Calls                     int
	Reads                     int
	Writes                    map[string]string
	Requeue                   bool
	After                     time.Duration
}

func captureScenario(t *testing.T, name string, observe bool, install func(*AppReconciler)) (*captureRound, outcome) {
	t.Helper()
	r := &captureRound{observe: observe, scenario: name, votes: []map[string]any{}, writes: map[string]string{
		"prewrite": "not_attempted", "spec": "not_attempted", "status": "not_attempted", "timer": "not_attempted",
	}}
	app := newTestApp("sample", 4)
	r.versions = map[string]string{}
	app.UID = "fake-app"
	if name != "finalizer" {
		app.Finalizers = []string{appFinalizer}
	}
	if name != "no-policy" {
		app.Spec.Scaling = &a.ScalingPolicy{MinReplicas: 1, MaxReplicas: 10, CooldownSeconds: 120,
			Metrics: []a.MetricTarget{{Type: a.MetricQPS, Target: "10"}, {Type: a.MetricQPS, Target: "20"}}}
	}
	if name == "decline" {
		now := captureClock()
		if install != nil {
			now = time.Now()
		}
		at := metav1.NewTime(now.Add(-61 * time.Second))
		app.Status.BelowTargetSince = &at
	}
	write := func(stage string, obj client.Object, patch func() error) error {
		if r.writes[stage] != "not_attempted" {
			t.Fatalf("%s: repeated patch %s", name, stage)
		}
		r.writes[stage] = "failed"
		if name == stage+"-failure" {
			return errors.New("injected fake client error")
		}
		err := patch()
		if err == nil {
			r.writes[stage] = "ok"
			r.versions[stage] = obj.GetResourceVersion()
		}
		return err
	}
	hooks := interceptor.Funcs{
		Get: func(ctx context.Context, c client.WithWatch, key client.ObjectKey, obj client.Object, opts ...client.GetOption) error {
			r.reads++
			return c.Get(ctx, key, obj, opts...)
		},
		List: func(ctx context.Context, c client.WithWatch, list client.ObjectList, opts ...client.ListOption) error {
			r.reads++
			if _, ok := list.(*corev1.PodList); ok && name == "inspect-failure" {
				return errors.New("injected Pod list failure")
			}
			return c.List(ctx, list, opts...)
		},
		SubResourcePatch: func(ctx context.Context, c client.Client, sub string, obj client.Object, p client.Patch, opts ...client.SubResourcePatchOption) error {
			data, err := p.Data(obj)
			if err != nil {
				return err
			}
			stage := "status"
			if bytes.Contains(data, []byte("lastScalingAt")) {
				stage = "prewrite"
			}
			if bytes.Contains(data, []byte("belowTargetSince")) {
				stage = "timer"
			}
			return write(stage, obj, func() error { return c.SubResource(sub).Patch(ctx, obj, p, opts...) })
		},
		Patch: func(ctx context.Context, c client.WithWatch, obj client.Object, p client.Patch, opts ...client.PatchOption) error {
			if _, isApp := obj.(*a.App); !isApp {
				return c.Patch(ctx, obj, p, opts...)
			}
			return write("spec", obj, func() error { return c.Patch(ctx, obj, p, opts...) })
		},
	}
	c := fake.NewClientBuilder().WithScheme(testScheme(t)).WithStatusSubresource(&a.App{}).WithObjects(app).WithInterceptorFuncs(hooks).Build()
	ctrl := newTestReconciler(c)
	if install != nil && observe {
		install(ctrl)
	}
	if name != "no-source" {
		ctrl.Scaler.WithMetricsSource(r)
	}
	ctx := context.WithValue(context.Background(), "replay-decide", r.decide)
	req := reconcileReq(app.Name)
	res, err := ctrl.Reconcile(ctx, req)
	var got a.App
	if getErr := c.Get(ctx, req.NamespacedName, &got); getErr != nil {
		t.Fatal(getErr)
	}
	return r, outcome{*got.Spec.Replicas, got.Status.DesiredReplicas, err != nil, got.Status.LastScalingAt != nil,
		got.Status.BelowTargetSince != nil, r.queries, r.reads, r.writes, res.Requeue, res.RequeueAfter}
}

func TestReplayCapture(t *testing.T) {
	runScenarios(t, nil)
}

func runScenarios(t *testing.T, install func(*AppReconciler)) {
	f, err := os.OpenFile(os.Getenv("REPLAY_OUTPUT"), os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close()
	enc := json.NewEncoder(f)
	scenarios := []string{"success", "prewrite-failure", "spec-failure", "status-failure", "decline", "timer", "timer-failure", "abstain", "no-policy", "no-source", "finalizer"}
	if os.Getenv("REPLAY_INSPECT_FAILURE") == "1" {
		scenarios = append(scenarios, "inspect-failure")
	}
	for i, name := range scenarios {
		_, control := captureScenario(t, name, false, install)
		row, observed := captureScenario(t, name, true, install)
		if !reflect.DeepEqual(control, observed) || observed.Calls != len(row.votes) {
			t.Fatalf("%s changed behavior: %+v vs %+v", name, control, observed)
		}
		// Native runs keep the fake client's observations in a separate file.
		// The sink's JSONL is never rewritten or supplemented by this test.
		if install != nil {
			if err := enc.Encode(map[string]any{
				"scenario": name, "result": row.writes, "votes": row.votes, "write_versions": row.versions,
				"persisted": observed.Replicas, "reported": observed.Desired, "returned_error": observed.Failed,
				"queries": observed.Calls, "last_scaling_at_present": observed.Prewritten,
				"below_target_since_present": observed.Timer,
			}); err != nil {
				t.Fatal(err)
			}
			continue
		}
		record := map[string]any{
			"v": 1, "build": os.Getenv("REPLAY_BUILD"), "run": os.Getenv("REPLAY_RUN"), "instance": "test/one", "seq": i + 1,
			"at": captureClock().Format(time.RFC3339Nano), "path": "scaler", "evaluated": row.decision != nil,
			"scenario": name, "input": row.input, "decision": row.decision, "votes": row.votes, "result": row.writes,
			"persisted": observed.Replicas, "reported": observed.Desired, "returned_error": observed.Failed, "queries": observed.Calls,
			"last_scaling_at_present": observed.Prewritten, "below_target_since_present": observed.Timer,
		}
		if name == "finalizer" {
			record["path"] = "finalizer"
		} else if name == "inspect-failure" && row.decision == nil {
			record["path"] = "inspect"
		}
		if err := enc.Encode(record); err != nil {
			t.Fatal(err)
		}
	}
}
