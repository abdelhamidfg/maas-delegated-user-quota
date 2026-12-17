const $ = id => document.getElementById(id);
const subscriptions = new Map();
let messages = [];
let busy = false;
let loading = false;
let selectionVersion = 0;

function drawSignal(canvas) {
  const { width, height } = canvas.getBoundingClientRect();
  if (!width || !height) return;
  const scale = Math.min(window.devicePixelRatio || 1, 2);
  canvas.width = width * scale;
  canvas.height = height * scale;
  const ctx = canvas.getContext('2d');
  ctx.scale(scale, scale);
  const mini = width < 200;
  const size = Math.min(width * .66, height * .89);
  // Project a rippled sheet of points onto the canvas.
  for (let row = 0; row <= 54; row++) {
    for (let col = 0; col <= 68; col++) {
      const u = col / 34 - 1, v = row / 27 - 1;
      const wave = .29 * Math.sin(4.2 * u + 2.4 * v) + .17 * Math.cos(4 * v - 1.7 * u);
      const x = width / 2 + size * (.61 * u + .33 * v);
      const y = height * .49 + size * (.19 * u - .32 * v + wave);
      const shade = Math.round(65 + 14 * Math.sin(3 * u + v) + 10 * v);
      ctx.fillStyle = `hsl(${259 + col / 7} 85% ${mini ? shade - 22 : shade}% )`;
      ctx.beginPath();
      ctx.arc(x, y, Math.max(.52, size / 245) * (1 + .2 * v), 0, Math.PI * 2);
      ctx.fill();
    }
  }
}
const observer = new ResizeObserver(entries => entries.forEach(({ target }) => drawSignal(target)));
document.querySelectorAll('canvas').forEach(canvas => observer.observe(canvas));

async function api(url, options) {
  const response = await fetch(url, options);
  const data = await response.json();
  if (!response.ok) {
    if (response.status === 401) showLogin(data.error);
    const error = new Error(data.error || 'The service could not complete the request.');
    error.remainingTokens = data.remainingTokens;
    throw error;
  }
  return data;
}

function showLogin(error) {
  $('workspace').hidden = $('account').hidden = true;
  $('landing').hidden = $('product').hidden = false;
  subscriptions.clear();
  showQuota(null);
  resetChat();
  if (error) {
    $('notice').textContent = error;
    $('notice').hidden = false;
  }
}

function options(select, placeholder, items) {
  const first = new Option(placeholder, '');
  first.disabled = true;
  select.replaceChildren(first, ...items.map(item => new Option(item.name, item.id)));
  select.value = '';
  select.disabled = items.length === 0;
}

const tokenCount = count => count.toLocaleString() + (count === 1 ? ' token' : ' tokens');

function formatRateLimit({ limit, window }) {
  const duration = Number(window.slice(0, -1));
  const unit = { s: 'second', m: 'minute', h: 'hour' }[window.at(-1)];
  const period = duration === 1 ? unit : duration + ' ' + unit + 's';
  return tokenCount(limit) + ' per ' + period;
}

function showQuota(model) {
  $('quota').hidden = !model;
  $('quota-balance').hidden = true;
  if (!model) return;
  let limit = 'Limit unavailable';
  if (model.unlimited) limit = 'Unlimited';
  else if (model.tokenRateLimits?.length) limit = model.tokenRateLimits.map(formatRateLimit).join('\n');
  $('quota-limit').textContent = limit;
}

function showRemaining(count) {
  $('quota-remaining').textContent = Number.isSafeInteger(count) && count >= 0 ? tokenCount(count) : 'Unavailable';
  $('quota-balance').hidden = false;
}

function controls() {
  const ready = Boolean($('model').value);
  $('prompt').disabled = !ready || busy;
  $('send').disabled = !ready || busy || !$('prompt').value.trim();
  $('new-chat').disabled = busy || !messages.length;
  $('subscription').disabled = busy || !subscriptions.size;
  $('model').disabled = busy || loading || $('model').options.length < 2;
}

function resetChat() {
  messages = [];
  $('transcript').replaceChildren();
  $('empty').hidden = false;
  $('chat-status').hidden = true;
  $('empty-hint').textContent = $('model').value ? 'Send a message to ' + $('model').selectedOptions[0].text + '.' : 'Choose a subscription and model to begin.';
  $('prompt').value = '';
  controls();
}

function addMessage(label, content) {
  const article = document.createElement('article');
  article.className = 'message';
  const heading = document.createElement('strong');
  heading.textContent = label;
  const body = document.createElement('p');
  body.textContent = content;
  article.append(heading, body);
  $('transcript').append(article);
  $('empty').hidden = true;
  $('transcript').scrollTop = $('transcript').scrollHeight;
  return article;
}

$('subscription').addEventListener('change', async () => {
  const sub = subscriptions.get($('subscription').value);
  const version = ++selectionVersion;
  options($('model'), 'Choose a model', []);
  showQuota(null);
  resetChat();
  $('details').hidden = false;
  $('description').textContent = sub.description;
  $('metadata').replaceChildren();
  const details = [['Subscription ID', sub.id], ['Priority', sub.priority], ['Included models', sub.refs.join(', ')]];
  for (const [label, value] of details) {
    if (value == null || value === '') continue;
    const term = document.createElement('dt'), definition = document.createElement('dd');
    term.textContent = label;
    definition.textContent = value;
    $('metadata').append(term, definition);
  }
  loading = true;
  $('access-status').textContent = 'Loading models…';
  try {
    if (sub.error) throw new Error(sub.error + ' Sign in again to retry.');
    const { models } = await api('/api/models?' + new URLSearchParams({ subscription: sub.id }));
    if (version !== selectionVersion) return;
    sub.models = models;
    options($('model'), 'Choose a model', models);
    $('access-status').textContent = models.length ? '' : 'No ready models are available for this subscription.';
  } catch (error) {
    if (version === selectionVersion) $('access-status').textContent = error.message;
  } finally {
    if (version === selectionVersion) {
      loading = false;
      controls();
    }
  }
});
$('model').addEventListener('change', () => {
  const sub = subscriptions.get($('subscription').value);
  showQuota(sub.models.find(model => model.id === $('model').value));
  resetChat();
  $('prompt').focus();
});
$('new-chat').addEventListener('click', () => {
  resetChat();
  $('prompt').focus();
});
$('prompt').addEventListener('input', controls);
$('prompt').addEventListener('keydown', event => {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    if (!$('send').disabled) $('chat-form').requestSubmit();
  }
});
$('chat-form').addEventListener('submit', async event => {
  event.preventDefault();
  if ($('send').disabled) return;
  const content = $('prompt').value.trim();
  const question = { role: 'user', content };
  const entry = addMessage('You', content);
  const modelName = $('model').selectedOptions[0].text;
  busy = true;
  $('prompt').value = '';
  controls();
  $('chat-status').className = 'hint';
  $('chat-status').textContent = 'Waiting for ' + modelName + '…';
  $('chat-status').hidden = false;
  try {
    const { reply, remainingTokens } = await api('/api/chat', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ subscription: $('subscription').value, model: $('model').value, messages: [...messages, question] })
    });
    showRemaining(remainingTokens);
    messages.push(question, { role: 'assistant', content: reply });
    addMessage(modelName, reply);
    $('chat-status').hidden = true;
  } catch (error) {
    showRemaining(error.remainingTokens);
    entry.remove();
    $('empty').hidden = messages.length > 0;
    $('prompt').value = content;
    $('chat-status').className = 'error';
    $('chat-status').textContent = error.message;
  } finally {
    busy = false;
    controls();
    $('prompt').focus();
  }
});

window.addEventListener('pageshow', event => { if (event.persisted) location.reload(); });
try {
  const session = await api('/api/session');
  if (session.appName) {
    document.title = session.appName + ' · ' + document.title;
    document.querySelectorAll('.eyebrow').forEach(label => {
      label.lastChild.textContent = session.appName;
    });
  }
  if (!session.user) {
    const errors = {
      login: 'Keycloak sign-in did not finish. Try signing in again.',
      exchange: 'Keycloak could not exchange the user token. Check the maas client and its audience configuration.',
      subscriptions: 'MaaS could not load your subscriptions. Check the MaaS connection and try again.'
    };
    showLogin(errors[new URLSearchParams(location.search).get('error')]);
  } else {
    $('account-name').textContent = $('username').textContent = session.user;
    for (const sub of session.subscriptions) subscriptions.set(sub.id, sub);
    options($('subscription'), 'Choose a subscription', session.subscriptions);
    if (!subscriptions.size) $('access-status').textContent = 'Your account has no model subscriptions.';
    $('account').hidden = $('workspace').hidden = false;
    $('product').hidden = true;
  }
} catch {
  showLogin('Could not load your session. Reload the page to try again.');
}
