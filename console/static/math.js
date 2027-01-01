/* 數學式排版：對話與Agent的回答共用。排版程式與字型都在主控台裡，不連外。
   認得 $…$、\(…\)（行內）與 $$…$$、\[…\]、\begin{align}…\end{align}（獨立一行）；金額這類的$不會被當成公式。
   用節點組出來（不用innerHTML）；畫過的公式留著，產生中每次重畫直接複製，不重排也不閃。 */

const MATH_ENV = "equation|align|alignat|gather|multline|cases|matrix|pmatrix|bmatrix|vmatrix|array|aligned|gathered|split";
// 行內的$：開頭後面、結尾前面不能是空白，結尾後面不能接數字（「$5到$10」是價錢）
const MATH_RX = /\\\(([\s\S]+?)\\\)|\$\$([\s\S]+?)\$\$|\\\[([\s\S]+?)\\\]|\$((?:[^\s$\\]|\\.)(?:(?:\\.|[^$\\\n])*?(?:[^\s$\\]|\\.))?)\$(?!\d)/.source;
const MATH_CACHE = new Map();
const MATH_KEEP = 800;

// 跨好幾行的公式先收成一行，後面的排版一次只看一行；沒寫完（還在產生）的不動，先照原文顯示
function mathJoin(text) {
  if (!/\$\$|\\\[|\\begin\{/.test(text)) return text;
  const rx = new RegExp(/`[^`\n]*`|\$\$[\s\S]+?\$\$|\\\[[\s\S]+?\\\]/.source + "|\\\\begin\\{((?:" + MATH_ENV + ")\\*?)\\}[\\s\\S]+?\\\\end\\{\\1\\}", "g");
  return text.replace(rx, (m, env) => {
    if (m[0] === "`") return m;
    const one = m.replace(/\s*\n\s*/g, " ");
    return env ? "$$" + one + "$$" : one;
  });
}

function mathNode(tex, display) {
  const key = (display ? "d" : "i") + tex;
  let n = MATH_CACHE.get(key);
  if (!n) {
    n = el(display ? "div" : "span", display ? "math-d" : "math-i");
    n.dataset.i18nSkip = "";
    try {
      katex.render(tex, n, { displayMode: display, throwOnError: true, strict: "ignore", trust: false, maxSize: 30, maxExpand: 500 });
    } catch (_) {
      // 看不懂的寫法照原文放，不要整段消失
      n.textContent = "";
      n.appendChild(el("code", null, tex));
    }
    if (MATH_CACHE.size >= MATH_KEEP) MATH_CACHE.clear();
    MATH_CACHE.set(key, n);
  }
  return n.cloneNode(true);
}
