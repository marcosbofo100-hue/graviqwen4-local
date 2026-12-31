import type { ReactNode } from 'react';

/**
 * Resaltado de sintaxis por línea, sin librerías externas.
 * Un único despachador por extensión usado por el editor (EditorPane) y por
 * el visor de diff (UnifiedDiffView): CSS/SCSS/Less, PHP, Lua, Java, HTML,
 * JSON, YAML, TOML y Markdown; el resto cae en un resaltador genérico
 * (Python/JS/TS y demás) y txt/log quedan en plano.
 */

type Classify = (tok: string, line: string, index: number) => string | undefined;

function tokenize(line: string, re: RegExp, classify: Classify): ReactNode {
  const parts: ReactNode[] = [];
  let last = 0;
  let k = 0;
  for (const m of line.matchAll(re)) {
    const tok = m[0];
    const idx = m.index ?? 0;
    if (idx > last) parts.push(line.slice(last, idx));
    const cls = classify(tok, line, idx);
    parts.push(cls ? <span key={k++} className={cls}>{tok}</span> : tok);
    last = idx + tok.length;
  }
  if (last < line.length) parts.push(line.slice(last));
  return parts.length ? parts : ' ';
}

const TOKEN_RE =
  /(\/\/.*$|#.*$|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`|\b\d+(?:\.\d+)?\b|\b(?:import|from|export|default|const|let|var|function|async|await|return|if|else|elif|for|while|break|continue|try|except|finally|raise|class|def|pass|with|as|in|not|and|or|is|True|False|None|true|false|null|undefined|interface|type|extends|implements|new|throw|catch|switch|case|break|yield|lambda|self|cls)\b)/g;

function highlightGenericLine(line: string): ReactNode {
  return tokenize(line, TOKEN_RE, (tok) => {
    if (tok.startsWith('//') || tok.startsWith('#')) return 'tok-com';
    if (tok.startsWith('"') || tok.startsWith("'") || tok.startsWith('`')) return 'tok-str';
    if (/^\d/.test(tok)) return 'tok-num';
    return 'tok-kw';
  });
}

function highlightCssLine(line: string): ReactNode {
  const parts: ReactNode[] = [];
  let key = 0;
  const push = (text: string, cls?: string) => {
    if (!text) return;
    parts.push(cls ? <span key={key++} className={cls}>{text}</span> : text);
  };
  const trimmed = line.trim();
  if (trimmed.startsWith('/*')) return <span className="tok-com">{line}</span>;
  // At-rules: @keyframes name { / @media ...
  const atMatch = /^(\s*)(@[\w-]+)(\s*)([^\{]*?)(\s*\{)?/.exec(line);
  if (atMatch && line.includes('{')) {
    push(atMatch[1]);
    push(atMatch[2], 'tok-kw');
    push(atMatch[3]);
    push(atMatch[4] ?? '', 'tok-css-selector');
    push(atMatch[5] ?? '');
    return parts;
  }
  if (line.includes('{') && !line.includes(':') || line.includes('{') && /^[\s.#:*>+~\[\]]/.test(line)) {
    // Selector: todo hasta la llave.
    const brace = line.indexOf('{');
    push(line.slice(0, brace), 'tok-css-selector');
    push(line.slice(brace));
    return parts;
  }
  const propMatch = /^(\s*)([a-z-]+)(\s*:\s*)(.*)$/.exec(line);
  if (propMatch) {
    push(propMatch[1]);
    push(propMatch[2], 'tok-css-property');
    push(propMatch[3]);
    const rest = propMatch[4];
    const semi = rest.endsWith(';') ? ';' : '';
    const value = semi ? rest.slice(0, -1) : rest;
    // Colorear números/unidades dentro del valor.
    const numRe = /(\b\d+(?:\.\d+)?(?:px|rem|em|%|vh|vw|s|ms|fr|deg)?\b|var\([^)]+\)|#[0-9a-fA-F]{3,8}|rgba?\([^)]+\)|"[^"]*"|'[^']*')/g;
    let last = 0;
    let m: RegExpExecArray | null;
    while ((m = numRe.exec(value)) !== null) {
      push(value.slice(last, m.index));
      push(m[0], m[0].startsWith('#') || m[0].startsWith('var') ? 'tok-css-value' : 'tok-num');
      last = m.index + m[0].length;
    }
    push(value.slice(last));
    if (semi) push(semi);
    return parts;
  }
  return line;
}

const PHP_RE =
  /<\?php|\?>|\/\/.*$|#.*$|\/\*.*?\*\/|\/\*.*$|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\$[A-Za-z_]\w*|\b\d+(?:\.\d+)?\b|\b(?:echo|print|function|class|public|private|protected|static|return|if|else|elseif|for|foreach|while|do|switch|case|default|break|continue|try|catch|finally|throw|new|extends|implements|interface|abstract|final|const|var|use|namespace|as|require|include|include_once|require_once|global|isset|empty|unset|die|exit|true|false|null|and|or|xor|instanceof|clone|yield|match|readonly|enum|trait|goto|declare|list|array)\b/g;

function highlightPhpLine(line: string): ReactNode {
  return tokenize(line, PHP_RE, (tok) => {
    if (tok.startsWith('<?php') || tok === '?>') return 'tok-tag';
    if (tok.startsWith('//') || tok.startsWith('#') || tok.startsWith('/*')) return 'tok-com';
    if (tok.startsWith('"') || tok.startsWith("'")) return 'tok-str';
    if (tok.startsWith('$')) return 'tok-var';
    if (/^\d/.test(tok)) return 'tok-num';
    return 'tok-kw';
  });
}

const LUA_RE =
  /--\[\[[\s\S]*?\]\]|--\[\[.*$|--.*$|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\[\[.*?\]\]|\b\d+(?:\.\d+)?\b|\b(?:local|function|end|if|then|else|elseif|for|while|do|return|break|repeat|until|in|and|or|not|nil|true|false|pairs|ipairs|print|require|pcall|xpcall|error|assert|type|tostring|tonumber|select|rawget|rawset|rawlen|setmetatable|getmetatable|next|_G|_VERSION|math|string|table|io|os)\b/g;

function highlightLuaLine(line: string): ReactNode {
  return tokenize(line, LUA_RE, (tok) => {
    if (tok.startsWith('--')) return 'tok-com';
    if (tok.startsWith('"') || tok.startsWith("'") || tok.startsWith('[[')) return 'tok-str';
    if (/^\d/.test(tok)) return 'tok-num';
    return 'tok-kw';
  });
}

const JAVA_RE =
  /\/\/.*$|\/\*.*?\*\/|\/\*.*$|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|@\w+|\b\d[\d_]*(?:\.\d[\d_]*)?(?:[eE][+-]?\d+)?[fFLdD]?\b|\b(?:package|import|public|private|protected|static|final|abstract|class|interface|enum|extends|implements|void|int|long|short|byte|float|double|boolean|char|var|new|return|if|else|for|while|do|switch|case|default|break|continue|try|catch|finally|throw|throws|this|super|null|true|false|instanceof|synchronized|volatile|transient|native|strictfp|record|sealed|permits|yield|assert|goto|const)\b|[A-Z][A-Za-z0-9_]*\b/g;

function highlightJavaLine(line: string): ReactNode {
  return tokenize(line, JAVA_RE, (tok) => {
    if (tok.startsWith('//') || tok.startsWith('/*')) return 'tok-com';
    if (tok.startsWith('"') || tok.startsWith("'")) return 'tok-str';
    if (tok.startsWith('@')) return 'tok-kw';
    if (/^\d/.test(tok)) return 'tok-num';
    if (/^[A-Z]/.test(tok)) return 'tok-type';
    return 'tok-kw';
  });
}

const HTML_RE =
  /<!--.*?-->|<!--.*$|<!DOCTYPE[^>]*>|<\/?[A-Za-z][\w-]*|\/?>|[\w-]+(?=\s*=)|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|&[A-Za-z]+;|&#\d+;/g;

function highlightHtmlLine(line: string): ReactNode {
  return tokenize(line, HTML_RE, (tok) => {
    if (tok.startsWith('<!--')) return 'tok-com';
    if (tok.startsWith('<!DOCTYPE')) return 'tok-kw';
    if (tok.startsWith('<')) return 'tok-tag';
    if (tok === '>' || tok === '/>') return undefined;
    if (tok.startsWith('"') || tok.startsWith("'")) return 'tok-str';
    if (tok.startsWith('&')) return 'tok-num';
    return 'tok-attr';
  });
}

const JSON_RE = /"(?:\\.|[^"\\])*"|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|\b(?:true|false|null)\b/g;

function highlightJsonLine(line: string): ReactNode {
  return tokenize(line, JSON_RE, (tok, fullLine, idx) => {
    if (tok.startsWith('"')) {
      // Clave si tras la cadena viene un ':'.
      return fullLine.slice(idx + tok.length).trimStart().startsWith(':') ? 'tok-key' : 'tok-str';
    }
    if (/^-?\d/.test(tok)) return 'tok-num';
    return 'tok-kw';
  });
}

const YAML_RE =
  /"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|#.*$|-?\d+(?:\.\d+)?\b|\b(?:true|false|null|yes|no|on|off)\b|[\w-]+/g;

function highlightYamlLine(line: string): ReactNode {
  return tokenize(line, YAML_RE, (tok, fullLine, idx) => {
    if (tok.startsWith('"') || tok.startsWith("'")) return 'tok-str';
    if (tok.startsWith('#')) return 'tok-com';
    if (/^-?\d/.test(tok)) return 'tok-num';
    if (tok === '~' || /^(?:true|false|null|yes|no|on|off)$/.test(tok)) return 'tok-kw';
    // Palabra seguida de ':' -> clave.
    return fullLine.slice(idx + tok.length).trimStart().startsWith(':') ? 'tok-key' : undefined;
  });
}

const TOML_RE =
  /#.*$|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|^\s*\[[^\]]+\]|[\w-]+(?=\s*=)|-?\d+(?:\.\d+)?\b|\b(?:true|false)\b/g;

function highlightTomlLine(line: string): ReactNode {
  return tokenize(line, TOML_RE, (tok) => {
    if (tok.startsWith('#')) return 'tok-com';
    if (tok.startsWith('"') || tok.startsWith("'")) return 'tok-str';
    if (tok.startsWith('[')) return 'tok-tag';
    if (/^-?\d/.test(tok)) return 'tok-num';
    if (tok === 'true' || tok === 'false') return 'tok-kw';
    return 'tok-key';
  });
}

function highlightMarkdownLine(line: string): ReactNode {
  if (/^#{1,6}\s/.test(line)) return <span className="tok-md-heading">{line}</span>;
  const parts: ReactNode[] = [];
  const re = /(\*\*[^*]+\*\*|`[^`]+`|\[[^\]]+\]\([^)]+\)|\*[^*]+\*)/g;
  let last = 0;
  let k = 0;
  for (const m of line.matchAll(re)) {
    const tok = m[0];
    const idx = m.index ?? 0;
    if (idx > last) parts.push(line.slice(last, idx));
    const cls = tok.startsWith('**')
      ? 'tok-md-bold'
      : tok.startsWith('`')
        ? 'tok-md-code'
        : tok.startsWith('[')
          ? 'tok-md-link'
          : 'tok-md-italic';
    parts.push(<span key={k++} className={cls}>{tok}</span>);
    last = idx + tok.length;
  }
  if (last < line.length) parts.push(line.slice(last));
  return parts.length ? parts : line;
}

/* ------------------------------------------------------------------ */
/* Python: resaltado específico (docstrings multilínea, def/class,    */
/* tipos, builtins, decoradores, métodos y llamadas).                 */
/* ------------------------------------------------------------------ */

const PY_KEYWORDS = new Set([
  'and', 'as', 'assert', 'async', 'await', 'break', 'case', 'class', 'continue',
  'def', 'del', 'elif', 'else', 'except', 'finally', 'for', 'from', 'global',
  'if', 'import', 'in', 'is', 'lambda', 'match', 'nonlocal', 'not', 'or',
  'pass', 'raise', 'return', 'try', 'while', 'with', 'yield',
  'True', 'False', 'None',
]);

const PY_BUILTINS = new Set([
  'print', 'len', 'str', 'int', 'float', 'bool', 'bytes', 'bytearray', 'list',
  'dict', 'set', 'tuple', 'frozenset', 'range', 'enumerate', 'zip', 'map',
  'filter', 'sorted', 'reversed', 'abs', 'min', 'max', 'sum', 'round', 'any',
  'all', 'isinstance', 'issubclass', 'type', 'super', 'object', 'id', 'hash',
  'repr', 'input', 'open', 'vars', 'dir', 'getattr', 'setattr', 'hasattr',
  'callable', 'iter', 'next', 'Exception', 'ValueError', 'TypeError',
  'KeyError', 'IndexError', 'RuntimeError', 'NotImplementedError',
  'AttributeError', 'ImportError', 'ModuleNotFoundError', 'OSError',
  'FileNotFoundError', 'PermissionError', 'StopIteration', 'KeyboardInterrupt',
  'SystemExit', 'BaseException', 'ArithmeticError', 'OverflowError',
  'ZeroDivisionError', 'NameError', 'LookupError', 'AssertionError',
]);

/** Delimitador de triple-comilla activo ('"' o "'"), o null si no hay. */
export type TripleQuoteState = '"' | "'" | null;

/** Estado de triple-comilla tras procesar una línea (para docstrings). */
export function scanTripleState(line: string, state: TripleQuoteState): TripleQuoteState {
  let current: TripleQuoteState = state;
  let i = 0;
  while (i < line.length) {
    if (current) {
      if (line.startsWith(current.repeat(3), i)) {
        current = null;
        i += 3;
      } else {
        i += 1;
      }
      continue;
    }
    const c = line[i];
    if (c === '#') break;
    if (c === '"' || c === "'") {
      if (line.startsWith(c.repeat(3), i)) {
        current = c;
        i += 3;
      } else {
        i += 1;
        while (i < line.length && line[i] !== c) {
          if (line[i] === '\\') i += 1;
          i += 1;
        }
        i += 1;
      }
      continue;
    }
    i += 1;
  }
  return current;
}

/** Para cada línea, el delimitador de triple-comilla activo al empezar la línea. */
export function computeTripleQuoteStates(lines: string[]): TripleQuoteState[] {
  const states: TripleQuoteState[] = new Array(lines.length);
  let inTriple: TripleQuoteState = null;
  for (let i = 0; i < lines.length; i += 1) {
    states[i] = inTriple;
    inTriple = scanTripleState(lines[i], inTriple);
  }
  return states;
}

function highlightPythonLine(line: string, inTriple: TripleQuoteState = null): ReactNode {
  const parts: ReactNode[] = [];
  let key = 0;
  const push = (text: string, cls?: string) => {
    if (!text) return;
    parts.push(cls ? <span key={key++} className={cls}>{text}</span> : text);
  };
  let i = 0;

  // Continuación de docstring: todo string hasta el cierre del mismo delimitador.
  if (inTriple) {
    const close = line.indexOf(inTriple.repeat(3));
    if (close === -1) return <span className="tok-str">{line}</span>;
    push(line.slice(0, close + 3), 'tok-str');
    i = close + 3;
  }

  while (i < line.length) {
    const c = line[i];
    if (c === ' ' || c === '\t') {
      let j = i;
      while (j < line.length && (line[j] === ' ' || line[j] === '\t')) j += 1;
      push(line.slice(i, j));
      i = j;
      continue;
    }
    if (c === '#') {
      push(line.slice(i), 'tok-com');
      break;
    }
    // Decorador: @ident(.ident)*  -> tok-decorator
    if (c === '@') {
      const m = /^@[\w.]+/.exec(line.slice(i));
      if (m) {
        push(m[0], 'tok-decorator');
        i += m[0].length;
        continue;
      }
      push('@');
      i += 1;
      continue;
    }
    // String con prefijo opcional (r/b/f/u) o triple-comilla.
    if (/[rRbBfFuU]/.test(c) && (line[i + 1] === '"' || line[i + 1] === "'")) {
      const quote = line[i + 1];
      const isTriple = line.startsWith(quote.repeat(3), i + 1);
      const raw = c === 'r' || c === 'R';
      if (isTriple) {
        const close = line.indexOf(quote.repeat(3), i + 4);
        if (close === -1) {
          push(line.slice(i), 'tok-str');
          i = line.length;
        } else {
          push(line.slice(i, close + 3), 'tok-str');
          i = close + 3;
        }
      } else {
        let j = i + 2;
        while (j < line.length && line[j] !== quote) {
          if (!raw && line[j] === '\\') j += 1;
          j += 1;
        }
        push(line.slice(i, Math.min(j + 1, line.length)), 'tok-str');
        i = Math.min(j + 1, line.length);
      }
      continue;
    }
    if (c === '"' || c === "'") {
      const isTriple = line.startsWith(c.repeat(3), i);
      if (isTriple) {
        const close = line.indexOf(c.repeat(3), i + 3);
        if (close === -1) {
          push(line.slice(i), 'tok-str');
          i = line.length;
        } else {
          push(line.slice(i, close + 3), 'tok-str');
          i = close + 3;
        }
      } else {
        let j = i + 1;
        while (j < line.length && line[j] !== c) {
          if (line[j] === '\\') j += 1;
          j += 1;
        }
        push(line.slice(i, Math.min(j + 1, line.length)), 'tok-str');
        i = Math.min(j + 1, line.length);
      }
      continue;
    }
    // Número.
    if (/[0-9]/.test(c)) {
      const m = /^(?:0[xX][0-9a-fA-F_]+|0[oO][0-7_]+|0[bB][01_]+|\d[\d_]*(?:\.\d[\d_]*)?(?:[eE][+-]?\d+)?)/.exec(line.slice(i));
      if (m) {
        push(m[0], 'tok-num');
        i += m[0].length;
        continue;
      }
    }
    // Identificador.
    if (/[A-Za-z_]/.test(c)) {
      const m = /^[A-Za-z_]\w*/.exec(line.slice(i));
      if (!m) {
        push(c);
        i += 1;
        continue;
      }
      const word = m[0];
      const prev = line.slice(0, i).trimEnd();
      const next = line.slice(i + word.length).trimStart();
      let cls: string | undefined;
      if (PY_KEYWORDS.has(word)) cls = 'tok-kw';
      else if (word === 'self' || word === 'cls') cls = 'tok-var';
      else if (PY_BUILTINS.has(word)) cls = 'tok-type';
      else if (/^[A-Z]/.test(word)) cls = 'tok-type';
      else if (/(?:^|\s)(?:async\s+)?def$/.test(prev)) cls = 'tok-func';
      else if (/(?:^|\s)class$/.test(prev)) cls = 'tok-type';
      else if (prev.endsWith('.')) cls = 'tok-func';
      else if (next.startsWith('(')) cls = 'tok-func';
      push(word, cls);
      i += word.length;
      continue;
    }
    push(c);
    i += 1;
  }
  return parts.length ? parts : ' ';
}

/** Resalta una línea según la extensión (sin punto, en minúsculas). */
export function highlightLineForExt(
  line: string,
  ext: string,
  inTriple: TripleQuoteState = null,
): ReactNode {
  if (!line) return ' ';
  switch (ext.toLowerCase()) {
    case 'py':
      return highlightPythonLine(line, inTriple);
    case 'css':
    case 'scss':
    case 'less':
      return highlightCssLine(line);
    case 'php':
      return highlightPhpLine(line);
    case 'lua':
      return highlightLuaLine(line);
    case 'java':
      return highlightJavaLine(line);
    case 'html':
    case 'htm':
      return highlightHtmlLine(line);
    case 'json':
    case 'jsonc':
      return highlightJsonLine(line);
    case 'yaml':
    case 'yml':
      return highlightYamlLine(line);
    case 'toml':
      return highlightTomlLine(line);
    case 'md':
    case 'markdown':
      return highlightMarkdownLine(line);
    case 'txt':
    case 'log':
      return line;
    default:
      return highlightGenericLine(line);
  }
}
