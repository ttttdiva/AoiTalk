import { createContext } from "react";
import type { View } from "react-native";
import { MarkdownIt, parser, type ASTNode } from "react-native-markdown-display";
import type { DocsNode } from "../../types/api";

// Use the renderer's parser and defaults, including typographer, entity decoding,
// text grouping and list paragraph cleanup. Never project body_json metadata.
export const docsMarkdownParser = MarkdownIt({ typographer: true });
const blockTypes = new Set(["body", "paragraph", "blockquote", "bullet_list", "ordered_list", "list_item",
  "heading1", "heading2", "heading3", "heading4", "heading5", "heading6", "fence", "code_block",
  "table", "thead", "tbody", "tr", "pre"]);

export function projectDocBodyText(content: string, type: "markdown" | "code"): string {
  if (type === "code") return content;
  let result = "";
  const joinBlocks = (nodes: ASTNode[], parents: ASTNode[]): string => {
    let text = "";
    let previous: ASTNode | undefined;
    for (const node of nodes) {
      const value = visit(node, parents);
      if (value === "") continue;
      if (previous && (blockTypes.has(previous.type) || blockTypes.has(node.type))) text += "\n";
      text += value;
      previous = node;
    }
    return text;
  };
  const visit = (node: ASTNode, parents: ASTNode[]): string => {
    const children = () => node.children.map((child) => visit(child, [node, ...parents])).join("");
    switch (node.type) {
      case "text": case "code_inline": return node.content;
      case "softbreak": case "hardbreak": return "\n";
      // renderRules removes exactly one parser-added newline, not all whitespace.
      case "fence": case "code_block": return node.content.replace(/\n$/, "");
      case "image": case "hr": return "";
      case "body": case "blockquote": case "bullet_list": case "ordered_list":
      case "table": case "thead": case "tbody": return joinBlocks(node.children, [node, ...parents]);
      case "tr": return node.children.map((child) => visit(child, [node, ...parents])).join("\t");
      case "list_item": {
        // renderRules gives any bullet ancestor precedence, then finds ordered_list.
        const list = parents.some((parent) => parent.type === "bullet_list")
          ? undefined : parents.find((parent) => parent.type === "ordered_list");
        const marker = list
          ? `${Number(list.attributes.start ?? 1) + node.index}${node.markup}` : "•";
        return marker + joinBlocks(node.children, [node, ...parents]);
      }
      case "paragraph": case "textgroup": case "inline": case "span":
      case "strong": case "em": case "s": case "link": case "blocklink":
      case "heading1": case "heading2": case "heading3": case "heading4": case "heading5": case "heading6":
      case "th": case "td": case "pre": return children();
      default: return ""; // The renderer's unknown rule is null.
    }
  };
  // parser's published callback type is narrower than its actual AST-array API.
  parser(content, ((nodes: ASTNode[]) => {
    result = joinBlocks(nodes, []);
    return null;
  }) as unknown as Parameters<typeof parser>[1], docsMarkdownParser);
  return result;
}

export type DisplayedDocBody = {
  node: DocsNode;
  content: string;
  editing: boolean;
  auth: string | null;
  anchor: View | null;
};

/** The existing root header and virtual rows share the pane's copy-only surface. */
export const DocBodySelectionContext = createContext<{
  register(body: DisplayedDocBody): () => void;
  begin(nodeId: string, point: { pageX: number; pageY: number }): void;
} | null>(null);
