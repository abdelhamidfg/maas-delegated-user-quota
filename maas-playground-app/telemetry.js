import { MeterProvider, PeriodicExportingMetricReader } from '@opentelemetry/sdk-metrics';
import { resourceFromAttributes } from '@opentelemetry/resources';
import { OTLPMetricExporter } from '@opentelemetry/exporter-metrics-otlp-proto';

function tokenCount(value) {
  return Number.isSafeInteger(value) && value >= 0;
}

export function createTelemetry(config, reader) {
  const { appName, metricsEndpoint, exportInterval } = config;
  if (!metricsEndpoint && !reader) return;

  const provider = new MeterProvider({
    resource: resourceFromAttributes({
      'service.name': appName,
      'service.instance.id': process.env.HOSTNAME || appName
    }),
    readers: [reader ?? new PeriodicExportingMetricReader({
      exporter: new OTLPMetricExporter({ url: metricsEndpoint, timeoutMillis: 5000 }),
      exportIntervalMillis: exportInterval,
      exportTimeoutMillis: 6000
    })]
  });
  const meter = provider.getMeter('maas-playground');
  const tokens = meter.createCounter('maas_application_tokens');
  const requests = meter.createCounter('maas_application_requests');
  const missing = meter.createCounter('maas_application_missing_usage');
  const latency = meter.createHistogram('maas_application_request_duration', {
    unit: 's',
    advice: { explicitBucketBoundaries: [0.1, 0.25, 0.5, 1, 2, 3, 5, 10, 15, 30, 60, 90] }
  });
  const attributes = { application: appName };
  meter.createObservableGauge('maas_application_info').addCallback(result => {
    result.observe(1, attributes);
  });

  function record(subscription, model, status, duration, usage) {
    const labels = { ...attributes, subscription, model };
    requests.add(1, { ...labels, status: String(status) });
    latency.record(duration, labels);
    if (status < 200 || status >= 300) return;

    const { prompt_tokens: input, completion_tokens: output, total_tokens: total } = usage || {};
    if (tokenCount(input) && tokenCount(output)) {
      tokens.add(input, { ...labels, token_type: 'input' });
      tokens.add(output, { ...labels, token_type: 'output' });
    } else if (tokenCount(total)) {
      // Never count the total twice when a breakdown is available.
      tokens.add(total, { ...labels, token_type: 'unsplit' });
    } else {
      missing.add(1, labels);
    }
  }

  return { record, shutdown: () => provider.shutdown() };
}
