import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

const dir = dirname(fileURLToPath(import.meta.url));
const cssSource = readFileSync(join(dir, 'TaskDetail.module.css'), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '');
const definedClasses = new Set(
  Array.from(cssSource.matchAll(/\.([a-zA-Z_][a-zA-Z0-9_-]*)/g), (match) => match[1]),
);

const targetFiles = [
  'TaskDetail.tsx',
  'TaskCreate.tsx',
  'TaskParts.tsx',
  'TaskSubtasks.tsx',
  'TaskComments.tsx',
  'TaskDependencies.tsx',
  'TaskActivity.tsx',
  'References.tsx',
];

describe('TaskDetail.module.css class references', () => {
  it('defines every css.* class referenced by task detail components', () => {
    const missing: string[] = [];

    for (const file of targetFiles) {
      const source = readFileSync(join(dir, file), 'utf8');
      const used = new Set(Array.from(source.matchAll(/\bcss\.([a-zA-Z_][a-zA-Z0-9_]*)/g), (match) => match[1]));
      for (const name of [...used].sort()) {
        if (!definedClasses.has(name)) {
          missing.push(`${file}: css.${name}`);
        }
      }
    }

    expect(missing).toEqual([]);
  });
});
