const pause = milliseconds => new Promise(resolve => setTimeout(resolve, milliseconds));

// GET without a body, POST JSON with one. Failures carry the server's message.
export async function api(path, body) {
  const response = await fetch(`/api/library/${path}`, body === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || 'The library request failed.');
  return result;
}

// Send a file as the raw request body.
export async function upload(url, file, failure) {
  const response = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: file });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || failure);
  return result;
}

// Poll a media job until it finishes. Resolves to null once it is cancelled or
// no longer wanted (`current` turns false).
export async function waitJob(job, current = () => true) {
  while (current()) {
    const result = await api(`jobs/${job}`);
    if (!current()) return null;
    if (result.state === 'ready') return result.result;
    if (result.state === 'cancelled') return null;
    if (result.state === 'error') throw new Error(result.error);
    await pause(result.state === 'working' ? 350 : 200);
  }
  return null;
}
