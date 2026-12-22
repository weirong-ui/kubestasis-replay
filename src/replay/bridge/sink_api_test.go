// This test always starts an isolated control plane. Never load a kubeconfig.
package controller

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/go-logr/logr"
	a "github.com/weirong-ui/kubestasis/api/v1alpha1"
	"github.com/weirong-ui/kubestasis/internal/decisionsink"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/controller-runtime/pkg/envtest"
)

func TestReplaySinkAPI(t *testing.T) {
	existing := false
	env := &envtest.Environment{
		UseExistingCluster:    &existing,
		CRDDirectoryPaths:     []string{filepath.Join("..", "..", "config", "crd", "bases")},
		ErrorIfCRDPathMissing: true,
	}
	cfg, err := env.Start()
	if err != nil {
		t.Fatal(err)
	}
	defer func() {
		if err := env.Stop(); err != nil {
			t.Error(err)
		}
	}()
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	opts := client.Options{Scheme: testScheme(t)}
	writer, err := client.New(cfg, opts)
	if err != nil {
		t.Fatal(err)
	}
	reader, err := client.New(cfg, opts)
	if err != nil {
		t.Fatal(err)
	}
	app := newTestApp("sample", 4)
	app.Finalizers = []string{appFinalizer}
	app.Spec.Scaling = &a.ScalingPolicy{
		MinReplicas: 1, MaxReplicas: 10, CooldownSeconds: 120,
		Metrics: []a.MetricTarget{{Type: a.MetricQPS, Target: "10"}},
	}
	if err := writer.Create(ctx, app); err != nil {
		t.Fatal(err)
	}

	path := os.Getenv("REPLAY_SINK")
	sink, err := decisionsink.Open(path, "envtest", "test-process", os.Getenv("REPLAY_BUILD"), 4, logr.Discard())
	if err != nil {
		t.Fatal(err)
	}
	r := newTestReconciler(writer)
	r.Scaler.WithMetricsSource(fixedSource(6))
	r.DecisionSink = sink
	_, reconcileErr := r.Reconcile(ctx, reconcileReq(app.Name))
	stats, closeErr := sink.Close()
	if reconcileErr != nil || closeErr != nil || stats != (decisionsink.Stats{Submitted: 1, Written: 1}) {
		t.Fatalf("reconcile: %v, sink: %+v %v", reconcileErr, stats, closeErr)
	}
	var got a.App
	if err := reader.Get(ctx, client.ObjectKeyFromObject(app), &got); err != nil {
		t.Fatal(err)
	}
	var row decisionsink.Record
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	if err := json.Unmarshal(raw, &row); err != nil {
		t.Fatal(err)
	}
	if row.UID != app.UID || row.UID != got.UID || row.ResourceVersion != app.ResourceVersion ||
		row.Versions["status"] != got.ResourceVersion || got.Spec.Replicas == nil || *got.Spec.Replicas != 6 ||
		got.Status.DesiredReplicas != 6 || got.Status.LastScalingAt == nil {
		t.Fatalf("capture differs from independent App read: %s", raw)
	}
}
