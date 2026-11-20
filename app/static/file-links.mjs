/* Resolve Markdown link and image destinations inside the read-only project file browser. */

function decode(value) {
  /** Percent-decode value; return it unchanged when it is not valid encoding. */
  try { return decodeURIComponent(value); } catch { return value; }
}

export function slugify(text) {
  /** Convert heading text into a GitHub-style anchor: lowercase, punctuation removed, spaces as hyphens. */
  return text.trim().toLowerCase().replace(/[^\p{L}\p{N}\p{M}\s_-]/gu, '').replace(/\s/g, '-');
}

export function resolveRelative(baseDir, destination) {
  /** Resolve a Markdown destination against the folder baseDir; return {path, hash, directory}, or null for external, empty, or root-escaping destinations (path is null for a same-file anchor). */
  if (!destination || /^[a-z][a-z0-9+.-]*:/i.test(destination) || destination.startsWith('//')) return null;
  const hashAt = destination.indexOf('#');
  const hash = hashAt < 0 ? '' : decode(destination.slice(hashAt + 1));
  const target = (hashAt < 0 ? destination : destination.slice(0, hashAt)).split('?')[0];
  if (!target) return hash ? { path: null, hash, directory: false } : null;
  const segments = target.startsWith('/') ? [] : baseDir.split('/').filter(Boolean);
  for (const part of decode(target).split('/')) {
    if (!part || part === '.') continue;
    if (part !== '..') { segments.push(part); continue; }
    if (!segments.length) return null;
    segments.pop();
  }
  return { path: segments.join('/'), hash, directory: target.endsWith('/') };
}
