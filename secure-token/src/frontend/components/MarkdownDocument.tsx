import { ReactNode } from "react";

function safeLink(value: string): string | null {
  try {
    const url = new URL(value);
    return url.protocol === "https:" || url.protocol === "http:" ? url.toString() : null;
  } catch {
    return null;
  }
}

function renderInline(text: string): ReactNode[] {
  const tokenPattern = /(\*\*[^*]+\*\*|`[^`]+`|\[[^\]]+\]\([^)]+\))/g;
  return text.split(tokenPattern).filter(Boolean).map((token, index) => {
    if (token.startsWith("**") && token.endsWith("**")) return <strong key={index}>{token.slice(2, -2)}</strong>;
    if (token.startsWith("`") && token.endsWith("`")) return <code key={index}>{token.slice(1, -1)}</code>;
    const link = token.match(/^\[([^\]]+)\]\(([^)]+)\)$/);
    if (link) {
      const href = safeLink(link[2]);
      return href ? <a key={index} href={href} target="_blank" rel="noreferrer">{link[1]}</a> : <span key={index}>{link[1]}</span>;
    }
    return token;
  });
}

export function MarkdownDocument({ markdown }: { markdown: string }) {
  const lines = markdown.replace(/\r\n/g, "\n").split("\n");
  const blocks: ReactNode[] = [];
  let index = 0;
  let key = 0;

  while (index < lines.length) {
    const line = lines[index];
    if (!line.trim()) { index += 1; continue; }
    const fence = line.match(/^```([\w+-]*)\s*$/);
    if (fence) {
      const code: string[] = [];
      index += 1;
      while (index < lines.length && !/^```\s*$/.test(lines[index])) code.push(lines[index++]);
      index += 1;
      blocks.push(<pre key={key++}><code>{code.join("\n")}</code></pre>);
      continue;
    }
    const heading = line.match(/^(#{1,4})\s+(.+)$/);
    if (heading) {
      const Tag = `h${heading[1].length}` as "h1" | "h2" | "h3" | "h4";
      blocks.push(<Tag key={key++}>{renderInline(heading[2])}</Tag>);
      index += 1;
      continue;
    }
    if (/^\s*(---+|\*\*\*+)\s*$/.test(line)) {
      blocks.push(<hr key={key++} />);
      index += 1;
      continue;
    }
    if (/^>\s?/.test(line)) {
      const quote: string[] = [];
      while (index < lines.length && /^>\s?/.test(lines[index])) quote.push(lines[index++].replace(/^>\s?/, ""));
      blocks.push(<blockquote key={key++}>{quote.map((item, itemIndex) => <p key={itemIndex}>{renderInline(item)}</p>)}</blockquote>);
      continue;
    }
    const listMatch = line.match(/^\s*([-*+] |\d+\. )/);
    if (listMatch) {
      const ordered = /^\s*\d+\. /.test(line);
      const items: ReactNode[] = [];
      while (index < lines.length && /^\s*(?:[-*+] |\d+\. )/.test(lines[index])) {
        items.push(<li key={items.length}>{renderInline(lines[index].replace(/^\s*(?:[-*+] |\d+\. )/, ""))}</li>);
        index += 1;
      }
      blocks.push(ordered ? <ol key={key++}>{items}</ol> : <ul key={key++}>{items}</ul>);
      continue;
    }
    const paragraph: string[] = [];
    while (index < lines.length && lines[index].trim() && !/^(#{1,4}\s|>\s?|```|\s*(?:[-*+] |\d+\. )|\s*(---+|\*\*\*+)\s*$)/.test(lines[index])) {
      paragraph.push(lines[index++].trim());
    }
    if (paragraph.length) blocks.push(<p key={key++}>{renderInline(paragraph.join(" "))}</p>);
    else index += 1;
  }

  return <article className="markdown-document">{blocks}</article>;
}
