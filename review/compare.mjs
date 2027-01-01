/**
 * What do the other Markdown tools make of the same text?
 *
 * Reads `{"text": "..."}` on stdin and prints one JSON object: what Prettier rewrites it to, and
 * what markdownlint and each remark-lint preset report. With `--catalog` it prints instead what
 * each tool ships: markdownlint's rules with their default settings, the rules its own styles
 * switch off, and the rules in each remark-lint preset.
 *
 * Every tool runs with its own defaults, because the question is what each one does to a repo
 * that just installs it.
 */

import { readFileSync } from "node:fs";

import { lint } from "markdownlint/sync";
import * as prettier from "prettier";
import { remark } from "remark";
import remarkFrontmatter from "remark-frontmatter";
import remarkGfm from "remark-gfm";
import presetConsistent from "remark-preset-lint-consistent";
import presetStyleGuide from "remark-preset-lint-markdown-style-guide";
import presetRecommended from "remark-preset-lint-recommended";

// Read from disk, not imported: markdownlint's `exports` hides its schema and its package.json.
const packageFile = (path) => JSON.parse(readFileSync(new URL(`./node_modules/${path}`, import.meta.url), "utf8"));
const version = (name) => packageFile(`${name}/package.json`).version;

const PRESETS = {
  recommended: presetRecommended,
  consistent: presetConsistent,
  "markdown-style-guide": presetStyleGuide,
};

/** The remark-lint rule a preset entry names, whether it is listed bare or as `[rule, option]`. */
function ruleName(entry) {
  const plugin = Array.isArray(entry) ? entry[0] : entry;
  return (plugin.name || "").replace(/^remark-lint:/, "remark-lint-");
}

function catalog() {
  const schema = packageFile("markdownlint/schema/markdownlint-config-schema.json");
  const rules = {};
  for (const [code, rule] of Object.entries(schema.properties)) {
    if (!/^MD\d+$/.test(code)) continue;
    // "MD007/ul-indent : Unordered list indentation : https://…/md007.md"
    const [id, summary, url] = rule.description.split(" : ");
    const settings = {};
    const options = rule.oneOf.find((shape) => shape.type === "object").properties;
    for (const [key, setting] of Object.entries(options)) {
      if (key !== "enabled" && key !== "severity") settings[key] = setting.default;
    }
    rules[code] = { name: id.split("/")[1], summary, url, settings };
  }
  /**
   * The rule codes a style file switches off. A style names a rule by code or by name, or names
   * a tag, which the schema describes as "whitespace : MD009, MD010, …".
   */
  const off = (style) => [
    ...new Set(
      Object.entries(packageFile(`markdownlint/style/${style}.json`))
        .filter(([, value]) => value === false)
        .flatMap(([key]) => schema.properties[key].description.match(/MD\d+/g)),
    ),
  ].sort();
  return {
    versions: Object.fromEntries(
      ["prettier", "markdownlint", "remark", ...Object.keys(PRESETS).map((p) => `remark-preset-lint-${p}`)].map(
        (name) => [name, version(name)],
      ),
    ),
    markdownlint: { rules, offForPrettier: off("prettier"), offWhenRelaxed: off("relaxed") },
    remark: Object.fromEntries(
      Object.entries(PRESETS).map(([name, preset]) => [
        name,
        preset.plugins.map(ruleName).filter((rule) => rule.startsWith("remark-lint-")),
      ]),
    ),
  };
}

async function compare(text) {
  const result = { prettier: {}, markdownlint: {}, remark: {} };
  try {
    result.prettier.output = await prettier.format(text, { parser: "markdown" });
  } catch (error) {
    result.prettier.error = String(error.message).split("\n")[0];
  }
  try {
    result.markdownlint.warnings = lint({ strings: { text }, config: { default: true } }).text.map((hit) => ({
      rule: hit.ruleNames[0],
      name: hit.ruleNames[1],
      line: hit.lineNumber,
      message: [hit.ruleDescription, hit.errorDetail].filter(Boolean).join(": "),
      fixable: Boolean(hit.fixInfo),
    }));
  } catch (error) {
    result.markdownlint.error = String(error.message);
  }
  for (const [name, preset] of Object.entries(PRESETS)) {
    try {
      const file = await remark().use(remarkGfm).use(remarkFrontmatter).use(preset).process(text);
      result.remark[name] = file.messages.map((message) => ({
        rule: `remark-lint-${message.ruleId}`,
        line: message.line,
        message: message.reason,
      }));
    } catch (error) {
      result.remark[name] = { error: String(error.message) };
    }
  }
  return result;
}

const output = process.argv.includes("--catalog")
  ? catalog()
  : await compare(JSON.parse(readFileSync(0, "utf8")).text);
process.stdout.write(JSON.stringify(output));
