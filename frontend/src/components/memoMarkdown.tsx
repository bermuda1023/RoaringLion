import type { ReactNode } from 'react';

export interface TextEdit {
  value: string;
  selectionStart: number;
  selectionEnd: number;
}

/** A combined refresh stays at 0 until every section lands together, so the count appears only after a real step. */
export function refreshNotesLabel(progress: { completed: number; total: number } | null): string {
  if (!progress) return 'Refresh notes';
  if (progress.total > 1 && progress.completed > 0 && progress.completed < progress.total) {
    return `Refreshing notes... ${progress.completed}/${progress.total}`;
  }
  return 'Refreshing notes...';
}

export function wrapSelection(value: string, start: number, end: number, before: string, after: string): TextEdit {
  const selected = value.slice(start, end);
  const inner = selected.length > 0 ? selected : 'text';
  const next = value.slice(0, start) + before + inner + after + value.slice(end);
  const selectionStart = start + before.length;
  return {
    value: next,
    selectionStart,
    selectionEnd: selectionStart + inner.length,
  };
}

export function prefixLines(value: string, start: number, end: number, prefix: string): TextEdit {
  const anchor = Math.min(start, end);
  const selEnd = end > start ? end - 1 : start;
  const lineStart = value.lastIndexOf('\n', Math.max(0, anchor - 1)) + 1;
  const lineEndIdx = value.indexOf('\n', Math.max(lineStart, selEnd));
  const lineEnd = lineEndIdx === -1 ? value.length : lineEndIdx;
  const block = value.slice(lineStart, lineEnd);
  const nextBlock = block
    .split('\n')
    .map((line) => (line.startsWith(prefix) ? line : `${prefix}${line}`))
    .join('\n');
  return {
    value: value.slice(0, lineStart) + nextBlock + value.slice(lineEnd),
    selectionStart: lineStart,
    selectionEnd: lineStart + nextBlock.length,
  };
}

const TABLE_SNIPPET = '| Item | Figure |\n| --- | --- |\n|  |  |\n';

export function insertMarkdownTable(value: string, start: number, end: number): TextEdit {
  const padBefore = start > 0 && value[start - 1] !== '\n' ? '\n' : '';
  const padAfter = end < value.length && value[end] !== '\n' ? '\n' : '';
  const snippet = `${padBefore}${TABLE_SNIPPET}${padAfter}`;
  const selectionStart = start + padBefore.length;
  return {
    value: value.slice(0, start) + snippet + value.slice(end),
    selectionStart,
    selectionEnd: selectionStart + TABLE_SNIPPET.length,
  };
}

type Block =
  | { kind: 'h'; level: number; text: string }
  | { kind: 'p'; lines: string[] }
  | { kind: 'ul'; items: string[] }
  | { kind: 'ol'; items: string[] }
  | { kind: 'table'; headers: string[]; rows: string[][] };

const HEADING = /^(#{1,6})\s+(\S.*)$/;
const BULLET = /^[-*]\s+(\S.*)$/;
const ORDERED = /^\d+\.\s+(\S.*)$/;
const SEPARATOR = /^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$/;

function splitRow(line: string): string[] {
  let raw = line.trim();
  if (raw.startsWith('|')) raw = raw.slice(1);
  if (raw.endsWith('|')) raw = raw.slice(0, -1);
  return raw.split('|').map((cell) => cell.trim());
}

function isTableStart(lines: string[], index: number): boolean {
  if (index + 1 >= lines.length) return false;
  if (!lines[index].includes('|')) return false;
  if (!SEPARATOR.test(lines[index + 1].trim())) return false;
  return splitRow(lines[index]).length >= 1;
}

export function parseMemoMarkdown(source: string): Block[] {
  const lines = source.replace(/\r\n/g, '\n').replace(/\r/g, '\n').split('\n');
  const blocks: Block[] = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (line.trim() === '') {
      i += 1;
      continue;
    }
    const heading = HEADING.exec(line.trim());
    if (heading) {
      blocks.push({ kind: 'h', level: heading[1].length, text: heading[2] });
      i += 1;
      continue;
    }
    if (isTableStart(lines, i)) {
      const headers = splitRow(lines[i]);
      i += 2;
      const rows: string[][] = [];
      while (i < lines.length && lines[i].trim() !== '' && lines[i].includes('|')) {
        if (SEPARATOR.test(lines[i].trim())) {
          i += 1;
          continue;
        }
        const cells = splitRow(lines[i]);
        rows.push(headers.map((_, col) => cells[col] ?? ''));
        i += 1;
      }
      blocks.push({ kind: 'table', headers, rows });
      continue;
    }
    if (BULLET.test(line.trim())) {
      const items: string[] = [];
      while (i < lines.length) {
        const match = BULLET.exec(lines[i].trim());
        if (!match) break;
        items.push(match[1]);
        i += 1;
      }
      blocks.push({ kind: 'ul', items });
      continue;
    }
    if (ORDERED.test(line.trim())) {
      const items: string[] = [];
      while (i < lines.length) {
        const match = ORDERED.exec(lines[i].trim());
        if (!match) break;
        items.push(match[1]);
        i += 1;
      }
      blocks.push({ kind: 'ol', items });
      continue;
    }
    const para: string[] = [];
    while (i < lines.length && lines[i].trim() !== '') {
      const trimmed = lines[i].trim();
      if (HEADING.test(trimmed) || BULLET.test(trimmed) || ORDERED.test(trimmed) || isTableStart(lines, i)) break;
      para.push(trimmed);
      i += 1;
    }
    if (para.length) blocks.push({ kind: 'p', lines: para });
  }
  return blocks;
}

function safeLink(url: string): string | null {
  const trimmed = url.trim();
  if (/^https:\/\//i.test(trimmed) || /^http:\/\//i.test(trimmed)) return trimmed;
  return null;
}

function renderInline(text: string, keyPrefix: string): ReactNode[] {
  const nodes: ReactNode[] = [];
  let i = 0;
  let plainStart = 0;
  const pushPlain = (to: number) => {
    if (to > plainStart) nodes.push(text.slice(plainStart, to));
  };
  while (i < text.length) {
    if (text.startsWith('**', i)) {
      const close = text.indexOf('**', i + 2);
      if (close !== -1) {
        pushPlain(i);
        nodes.push(<strong key={`${keyPrefix}-b-${i}`}>{renderInline(text.slice(i + 2, close), `${keyPrefix}-b-${i}`)}</strong>);
        i = close + 2;
        plainStart = i;
        continue;
      }
    }
    if (text[i] === '*' && text[i + 1] !== '*') {
      const close = text.indexOf('*', i + 1);
      if (close > i + 1) {
        pushPlain(i);
        nodes.push(<em key={`${keyPrefix}-i-${i}`}>{text.slice(i + 1, close)}</em>);
        i = close + 1;
        plainStart = i;
        continue;
      }
    }
    if (text[i] === '[') {
      const labelEnd = text.indexOf(']', i + 1);
      if (labelEnd > i + 1 && text[labelEnd + 1] === '(') {
        const urlEnd = text.indexOf(')', labelEnd + 2);
        if (urlEnd !== -1) {
          const label = text.slice(i + 1, labelEnd);
          const href = safeLink(text.slice(labelEnd + 2, urlEnd));
          pushPlain(i);
          if (href) {
            nodes.push(
              <a key={`${keyPrefix}-a-${i}`} href={href} rel="noreferrer noopener" target="_blank">
                {renderInline(label, `${keyPrefix}-a-${i}`)}
              </a>,
            );
          } else {
            nodes.push(text.slice(i, urlEnd + 1));
          }
          i = urlEnd + 1;
          plainStart = i;
          continue;
        }
      }
    }
    i += 1;
  }
  pushPlain(text.length);
  return nodes;
}

function Heading({ level, children }: { level: number; children: ReactNode }) {
  if (level <= 1) return <h1 className="uw-memo-h">{children}</h1>;
  if (level === 2) return <h2 className="uw-memo-h">{children}</h2>;
  if (level === 3) return <h3 className="uw-memo-h">{children}</h3>;
  return <h4 className="uw-memo-h">{children}</h4>;
}

export function MemoMarkdown({ source }: { source: string }) {
  const blocks = parseMemoMarkdown(source);
  return (
    <div className="uw-memo-md">
      {blocks.map((block, index) => {
        if (block.kind === 'h') {
          return <Heading key={index} level={block.level}>{renderInline(block.text, `h${index}`)}</Heading>;
        }
        if (block.kind === 'p') {
          return (
            <p key={index}>
              {block.lines.map((line, lineIndex) => (
                <span key={lineIndex}>
                  {lineIndex > 0 ? <br /> : null}
                  {renderInline(line, `p${index}-${lineIndex}`)}
                </span>
              ))}
            </p>
          );
        }
        if (block.kind === 'ul' || block.kind === 'ol') {
          const Tag = block.kind === 'ul' ? 'ul' : 'ol';
          return (
            <Tag key={index}>
              {block.items.map((item, itemIndex) => (
                <li key={itemIndex}>{renderInline(item, `${block.kind}${index}-${itemIndex}`)}</li>
              ))}
            </Tag>
          );
        }
        return (
          <div key={index} className="uw-memo-table-wrap">
            <table className="uw-memo-table">
              <thead>
                <tr>
                  {block.headers.map((cell, cellIndex) => (
                    <th key={cellIndex} scope="col">{renderInline(cell, `th${index}-${cellIndex}`)}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {block.rows.map((row, rowIndex) => (
                  <tr key={rowIndex}>
                    {row.map((cell, cellIndex) => (
                      <td key={cellIndex}>{renderInline(cell, `td${index}-${rowIndex}-${cellIndex}`)}</td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        );
      })}
    </div>
  );
}
