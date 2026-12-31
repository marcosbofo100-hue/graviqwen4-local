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

/** Resalta una línea según la extensión (sin punto, en minúsculas). */
export function highlightLineForExt(line: string, ext: string): ReactNode {
  if (!line) return ' ';
  switch (ext.toLowerCase()) {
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
