import { api } from './api.js';
import { $, node, fileName } from './dom.js';

// The "Song folders" dialog: add, browse for and remove library folders,
// request a rescan and list the files the scan had to skip.
// Callbacks: onAdded(), onRemoved(), onError(message).
export class SongFolders {
  constructor({ onAdded, onRemoved, onError }) {
    Object.assign(this, { onAdded, onRemoved, onError });
    const dialog = $('folder-dialog');
    for (const id of ['folders', 'empty-add-folder']) $(id).addEventListener('click', () => dialog.showModal());
    $('close-folders').addEventListener('click', () => dialog.close());
    // A native picker left open would outlive the dialog that asked for it.
    dialog.addEventListener('close', () => api('folders/pick/cancel', {}).catch(() => {}));
    $('folder-form').addEventListener('submit', event => { event.preventDefault(); this.add(); });
    $('browse-folder').addEventListener('click', () => this.browse());
    $('rescan').addEventListener('click', () => this.rescan());
    $('skipped-files').addEventListener('toggle', () => this.showSkipped());
  }

  message(text) { $('folder-message').textContent = text; }

  // Reflect the latest library status. The folder list is rebuilt only when it changed.
  update(status) {
    $('rescan').disabled = status.scanning;
    $('skipped-files').hidden = !status.skipped;
    $('skipped-summary').textContent = `${status.skipped} files skipped`;
    const signature = JSON.stringify(status.roots);
    if (signature === this.signature) return;
    this.signature = signature;
    $('folder-list').replaceChildren(...status.roots.map(root => this.row(root)));
    $('no-folders').hidden = status.roots.length > 0;
  }

  row(root) {
    const li = node('li', 'folder-row');
    const info = node('div', 'folder-info');
    info.append(node('span', '', root.path), node('small', root.error ? 'folder-error' : '', root.error || 'Includes subfolders'));
    const remove = node('button', 'text-button', 'Remove'); remove.type = 'button';
    remove.setAttribute('aria-label', `Remove folder ${root.path}`);
    remove.addEventListener('click', async () => {
      try { await api('folders/remove', { id: root.id }); await this.onRemoved(); }
      catch (error) { this.message(error.message); }
    });
    li.append(info, remove);
    return li;
  }

  async add() {
    $('add-folder').disabled = true;
    try {
      await api('folders/add', { path: $('folder-path').value.trim() });
      $('folder-path').value = '';
      this.message('Folder added. Songs will appear as they are indexed.');
      this.onAdded();
    } catch (error) { this.message(error.message); }
    finally { $('add-folder').disabled = false; }
  }

  async browse() {
    $('browse-folder').disabled = true;
    this.message('Choose a folder…');
    try {
      const result = await api('folders/pick', {});
      if (result.path) $('folder-path').value = result.path;
      this.message('');
    } catch (error) { this.message(`${error.message} You can also paste the folder path.`); }
    finally { $('browse-folder').disabled = false; }
  }

  async rescan() {
    try { await api('rescan', {}); $('scan-status').textContent = 'Checking folders…'; }
    catch (error) { this.onError(error.message); }
  }

  async showSkipped() {
    if (!$('skipped-files').open) return;
    try {
      const result = await api('errors');
      $('skipped-list').replaceChildren(...result.items.map(item => node('li', '', `${fileName(item.path)} — ${item.error}`)));
    } catch (error) { this.onError(error.message); }
  }
}
