const languages = new Map([
  ["text/plain", "Обычный текст"],
  ["text/javascript", "JavaScript"],
  ["text/typescript", "TypeScript"],
  ["application/json", "JSON"],
  ["text/x-python", "Python"],
  ["text/x-csrc", "C"],
  ["text/x-c++src", "C++"],
  ["text/x-csharp", "C#"],
  ["text/x-java", "Java"],
  ["text/html", "HTML"],
  ["text/css", "CSS"],
  ["application/x-httpd-php", "PHP"],
  ["text/x-go", "Go"],
  ["text/x-rustsrc", "Rust"],
  ["text/x-sql", "SQL"],
  ["text/markdown", "Markdown"],
  ["text/yaml", "YAML"],
])

const signatures = [
  ["text/markdown", /^[ \t]*(?:~~~|```)/m],
  ["application/x-httpd-php", /<\?(?:php\b|=)/i],
  ["text/html", /^<(?:!doctype\s+html|!--|[a-z][\w-]*(?:\s|\/?>))/i],
  ["application/json", /^(?:\{\s*(?:"(?:[^"\\]|\\.)*"\s*:|\})|\[\s*(?:[\]{"\d-]|true\b|false\b|null\b))/],
  ["text/x-rustsrc", /^[ \t]*(?:pub +)?(?:async +)?fn +\w+|println!|use std::|let mut /m],
  ["text/x-go", /^[ \t]*(?:package +\w+[ \t]*$|func +\w+\s*\()|\bfmt\.Print/m],
  ["text/x-c++src", /#include\s*<(?:iostream|vector|string|algorithm|bits\/stdc\+\+\.h)>|\b(?:std::|using namespace std|cout\s*<<)/],
  ["text/x-csrc", /^[ \t]*#\s*include\b|\b(?:int main|printf|scanf)\s*\(/m],
  ["text/x-csharp", /\b(?:using System|Console\.Write|namespace\s+\w+|static void Main\b)/],
  ["text/x-java", /\b(?:import java\.|public class |System\.out\.|public static void main\b)/],
  ["text/x-python", /^[ \t]*(?:#!.*\bpython|(?:async )?def +\w+|class +\w+.*:[ \t]*$|if __name__)/m],
  ["text/x-python", /^[ \t]*(?:from +[\w.]+ +import |import +[\w.]+(?: +as +\w+)?[ \t]*$)/m],
  ["text/x-sql", /^[ \t]*select\s+(?:[\d*']|\S.{0,256}\s+from\b)/im],
  ["text/x-sql", /^[ \t]*(?:insert into |update +\S+ +set |delete from |create (?:table|view|index) |alter table )/im],
  ["text/typescript", /\b(?:interface|enum)\s+\w+|\btype\s+\w+\s*=|:\s*(?:string|boolean|number|unknown|any|void)\b|\b(?:const|let|var)\s+\w+\s*:/],
  ["text/javascript", /\b(?:(?:const|let|var|function)\s+[\w$]+|console\.|document\.|export default |import .* from )|=>/],
  ["text/x-python", /^[ \t]*print *\(/m],
  ["text/markdown", /^#{1,6} +\S/m],
  ["text/css", /^[ \t]*(?:@(?:media|import|font-face|keyframes)\b|[.#:\w*][^{};\n]*\{\s*[\w-]+\s*:)/m],
  ["text/yaml", /^(?:---[ \t]*$|[ \t]*(?:- )?[\w.-]+:\s)/m],
  ["text/markdown", /^(?:[-*+] |\d+\. |> )\S|\[[^\]\n]+\]\([^)]+\)|\*\*[^*\n]+\*\*/m],
]

export const detectLanguage = (sample) => {
  const start = sample.trimStart()
  return signatures.find(([, pattern]) => pattern.test(start))?.[0] ?? "text/plain"
}

const modesByName = new Map(Array.from(languages, ([mode, label]) => [label, mode]))

export const languageForFile = ({ filename, language }) =>
  modesByName.get(language) ?? modesByName.get(window.CodeMirror.findModeByFileName(filename)?.name) ?? "auto"

export const bindLanguage = (cm, select, doc) => {
  const settings = doc.getMap("settings")
  const addOption = (value, label) => {
    const option = document.createElement("option")
    option.value = value
    option.textContent = label
    select.appendChild(option)
    return option
  }
  const auto = addOption("auto", "Авто")
  for (const [mode, label] of languages) {
    addOption(mode, label)
  }

  let timer
  let current
  const refresh = () => {
    clearTimeout(timer)
    const saved = settings.get("language")
    const manual = languages.has(saved)
    const mode = manual ? saved : detectLanguage(cm.getRange({ line: 0, ch: 0 }, cm.posFromIndex(8192)))
    const choice = manual ? saved : "auto"
    if (choice !== select.value) {
      select.value = choice
    }
    const label = manual ? "Авто" : "Авто · " + (mode === "text/plain" ? "текст" : languages.get(mode))
    if (auto.textContent !== label) {
      auto.textContent = label
    }
    if (mode !== current) {
      cm.setOption("mode", mode)
      current = mode
    }
  }

  const onEdit = () => {
    if (select.value === "auto") {
      clearTimeout(timer)
      timer = setTimeout(refresh, 250)
    }
  }
  const onSelect = () => {
    settings.set("language", select.value)
    doc.commit()
  }

  refresh()
  const unsubscribe = settings.subscribe(refresh)
  select.addEventListener("change", onSelect)
  cm.on("changes", onEdit)
  return () => {
    clearTimeout(timer)
    unsubscribe()
    cm.off("changes", onEdit)
    select.removeEventListener("change", onSelect)
  }
}
