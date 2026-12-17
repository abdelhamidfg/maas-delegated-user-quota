import test from 'node:test';
import assert from 'node:assert/strict';
import {
  AggregationTemporality, InMemoryMetricExporter, PeriodicExportingMetricReader
} from '@opentelemetry/sdk-metrics';
import { createTelemetry } from '../telemetry.js';

test('each instance reports only its own application, and counts each token once', async t => {
  for (const appName of ['chatbot-web', 'chatbot-mobile']) {
    const exporter = new InMemoryMetricExporter(AggregationTemporality.CUMULATIVE);
    const reader = new PeriodicExportingMetricReader({ exporter, exportIntervalMillis: 15000 });
    const telemetry = createTelemetry({ appName }, reader);
    t.after(() => telemetry.shutdown());
    telemetry.record('basic', 'qwen', 200, 0.1, { prompt_tokens: 8, completion_tokens: 3, total_tokens: 11 });
    telemetry.record('basic', 'qwen', 200, 0.2, { total_tokens: 7 });
    telemetry.record('basic', 'qwen', 200, 0.3);
    telemetry.record('basic', 'qwen', 429, 0.4);
    await reader.forceFlush();
    const batch = exporter.getMetrics()[0];
    assert.equal(batch.resource.attributes['service.name'], appName);
    const metrics = batch.scopeMetrics[0].metrics;
    for (const metric of metrics) {
      for (const point of metric.dataPoints) assert.equal(point.attributes.application, appName);
    }
    const points = suffix => metrics.find(m => m.descriptor.name === 'maas_application_' + suffix).dataPoints;
    assert.deepEqual(Object.fromEntries(points('tokens').map(p => [p.attributes.token_type, p.value])),
      { input: 8, output: 3, unsplit: 7 });
    assert.deepEqual(Object.fromEntries(points('requests').map(p => [p.attributes.status, p.value])),
      { 200: 3, 429: 1 });
    assert.equal(points('missing_usage')[0].value, 1);
    assert.equal(points('request_duration')[0].value.count, 4);
  }
});
