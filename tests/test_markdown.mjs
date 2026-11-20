import assert from 'node:assert/strict';
import { renderMarkdown, setEvidenceRepository } from '../app/static/markdown.mjs';

class FakeNode {
  /** Create a fake DOM node from tag and optional text; return the node. */
  constructor(tagName, value = '') {
    this.tagName = tagName.toUpperCase();
    this.children = [];
    this.value = value;
    this.attributes = new Map();
  }

  /** Append children to this node and return nothing. */
  append(...children) { this.children.push(...children); }

  /** Store a named attribute value and return nothing. */
  setAttribute(name, value) { this.attributes.set(name, value); }

  /** Record an event listener by event name and return nothing. */
  addEventListener(name, listener) { (this.listeners ??= new Map()).set(name, listener); }

  /** Replace child content with a text value and return nothing. */
  set textContent(value) { this.children = []; this.value = value; }

  /** Read descendant text and return its combined value. */
  get textContent() { return this.value + this.children.map((child) => child.textContent).join(''); }
}

globalThis.document = {
  createElement: (tag) => new FakeNode(tag),
  createTextNode: (value) => new FakeNode('#text', value),
};

function descendants(node, tagName) {
  /** Collect descendants of node with tagName and return them. */
  return node.children.flatMap((child) => [
    ...(child.tagName === tagName.toUpperCase() ? [child] : []),
    ...descendants(child, tagName),
  ]);
}

const plan = renderMarkdown('# 開発計画\n\n## 確認したいこと\n> [!IMPORTANT]\n> - **対象は？**：A／B\n\n## 目的\n> [!NOTE]\n> **速度を改善する**');
assert.equal(descendants(plan, 'h1')[0].textContent, '開発計画');
assert.equal(descendants(plan, 'h2').length, 2);
assert.equal(descendants(plan, 'aside').length, 2);
assert.equal(descendants(plan, 'strong').length, 2);
assert.equal(descendants(plan, 'li')[0].textContent, '対象は？：A／B');

const report = renderMarkdown('**結果**と `測定値`\n\n| 条件 | 値 |\n| --- | --- |\n| 前 | 10 |\n\n![グラフ](../evidence/plot.png)', 'abcdef123456');
assert.equal(descendants(report, 'table').length, 1);
assert.equal(descendants(report, 'code')[0].textContent, '測定値');
assert.equal(descendants(report, 'img')[0].src, '/api/tasks/abcdef123456/evidence/plot.png');
assert.equal(descendants(report, 'img')[0].loading, 'lazy');
assert.equal(descendants(report, 'img')[0].className, 'previewable-image');
assert.equal(descendants(report, 'img')[0].tabIndex, 0);
assert.equal(descendants(report, 'img')[0].attributes.get('role'), 'button');

setEvidenceRepository('gpu_solver');
const gpuReport = renderMarkdown('![GPU結果](../evidence/result.png)', 'abcdef123456');
assert.equal(descendants(gpuReport, 'img')[0].src, '/api/tasks/abcdef123456/evidence/result.png?repo=gpu_solver');
setEvidenceRepository('develop-agent');

globalThis.katex = { render: (source, node, options) => { node.textContent = `${options.displayMode ? 'block' : 'inline'}:${source}`; } };
const math = renderMarkdown('速度は $v = d/t$ です。\n\n$$\\frac{d}{t}$$');
assert.equal(descendants(math, 'span').find((node) => node.textContent === 'inline:v = d/t').textContent, 'inline:v = d/t');
assert.equal(descendants(math, 'div').find((node) => node.textContent === 'block:\\frac{d}{t}').textContent, 'block:\\frac{d}{t}');
delete globalThis.katex;

const unsafe = renderMarkdown('<script>alert(1)</script> [危険](javascript:alert)');
assert.equal(descendants(unsafe, 'script').length, 0);
assert.equal(descendants(unsafe, 'a').length, 0);
assert.match(unsafe.textContent, /<script>alert\(1\)<\/script>/);

console.log('Markdown rendering tests passed');

// Project-relative links and images in the file browser's Markdown preview.
import { resolveRelative, slugify } from '../app/static/file-links.mjs';

const clicked = [];
const projectDocument = renderMarkdown(
  '# 画面と Agent\n\n## 画面と Agent\n\n[ガイド](../docs/user-guide.md#使用量とリソースを見る)と[同じ文書](#画面と-agent)と[外部](https://example.com/)と[危険](javascript:alert(1))と[範囲外](../../outside.md)。\n\n![図](img/a.png) ![無効](../../x.png)',
  null,
  {
    headingIds: true,
    link: (destination) => {
      const resolved = resolveRelative('app', destination);
      if (!resolved) return null;
      return { href: '#', onClick: () => clicked.push(resolved) };
    },
    image: (destination) => {
      const resolved = resolveRelative('app', destination);
      return resolved?.path ? `/api/files/raw?path=${resolved.path}` : null;
    },
  },
);
const projectLinks = descendants(projectDocument, 'a');
assert.deepEqual(projectLinks.map((link) => link.textContent), ['ガイド', '同じ文書', '外部']);
projectLinks[0].listeners.get('click')({ preventDefault() {} });
projectLinks[1].listeners.get('click')({ preventDefault() {} });
assert.deepEqual(clicked, [
  { path: 'docs/user-guide.md', hash: '使用量とリソースを見る', directory: false },
  { path: null, hash: '画面と-agent', directory: false },
]);
assert.equal(projectLinks[2].target, '_blank');
assert.equal(projectLinks[2].listeners, undefined);
assert.match(projectDocument.textContent, /\[危険\]\(javascript:alert\(1\)\)/);
assert.match(projectDocument.textContent, /\[範囲外\]\(\.\.\/\.\.\/outside\.md\)/);
const projectImages = descendants(projectDocument, 'img');
assert.deepEqual(projectImages.map((image) => image.src), ['/api/files/raw?path=app/img/a.png']);
assert.match(projectDocument.textContent, /!\[無効\]\(\.\.\/\.\.\/x\.png\)/);
assert.deepEqual(descendants(projectDocument, 'h1').concat(descendants(projectDocument, 'h2')).map((heading) => heading.id), ['画面と-agent', '画面と-agent-1']);
assert.equal(descendants(renderMarkdown('# 見出し'), 'h1')[0].id, undefined);
assert.equal(descendants(renderMarkdown('[相対](docs/a.md)'), 'a').length, 0);

assert.deepEqual(resolveRelative('docs', '../README.md#環境構築と起動'), { path: 'README.md', hash: '環境構築と起動', directory: false });
assert.deepEqual(resolveRelative('', 'docs/development-guide.md#画面と-agent'), { path: 'docs/development-guide.md', hash: '画面と-agent', directory: false });
assert.deepEqual(resolveRelative('a/b', './c/../d.md?x=1'), { path: 'a/b/d.md', hash: '', directory: false });
assert.deepEqual(resolveRelative('a/b', '/top.md'), { path: 'top.md', hash: '', directory: false });
assert.deepEqual(resolveRelative('a', 'sub/'), { path: 'a/sub', hash: '', directory: true });
assert.deepEqual(resolveRelative('a', '../'), { path: '', hash: '', directory: true });
assert.deepEqual(resolveRelative('a', '#top'), { path: null, hash: 'top', directory: false });
assert.deepEqual(resolveRelative('a', '%E6%97%A5%E6%9C%AC.md'), { path: 'a/日本.md', hash: '', directory: false });
for (const rejected of ['', '#', 'https://example.com/a.md', 'mailto:a@example.com', '//example.com/a.md', '../../escape.md', 'javascript:alert(1)', 'a/../../escape.md']) {
  assert.equal(resolveRelative(rejected === 'a/../../escape.md' ? '' : 'a', rejected), null, rejected);
}
assert.equal(slugify('画面と Agent'), '画面と-agent');
assert.equal(slugify('  Hello, World! (v2) '), 'hello-world-v2');
assert.equal(slugify('使用量と リソース_を見る'), '使用量と-リソース_を見る');
console.log('Project link tests passed');
