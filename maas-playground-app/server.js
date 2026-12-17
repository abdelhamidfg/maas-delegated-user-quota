import { createApp } from './app.js';
import { configFromEnv } from './config.js';

import { createTelemetry } from './telemetry.js';

const config = configFromEnv(process.env);
const telemetry = createTelemetry(config);
const server = createApp(config, telemetry).listen(config.port, '0.0.0.0', () => {
  console.log(`Model playground listening on port ${config.port}`);
});
process.once('SIGTERM', () => {
  server.close(async () => {
    try {
      await telemetry?.shutdown();
    } catch {
      console.warn('Could not flush the final metrics batch.');
    }
  });
});
