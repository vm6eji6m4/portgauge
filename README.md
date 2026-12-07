# PortGauge

[![Built with Claude](https://img.shields.io/badge/Built%20with-Claude-D97757?logo=anthropic&logoColor=white)](https://claude.com/claude-code)
[![Reviewed by GPT](https://img.shields.io/badge/Reviewed%20by-GPT-412991)](https://openai.com/)
[![Rust drafts by Antigravity](https://img.shields.io/badge/Rust%20drafts%20by-Antigravity%20%28Gemini%29-4285F4)](https://antigravity.google/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green)](LICENSE)

> **讓 AI 幫你把 Python 改成 Rust，但對不對由程式來考，不由 AI 自己說。**
>
> *Let AI port your Python to Rust. Programs decide whether it is right, not the AI.*

**[中文](#中文) ｜ [English](#english)**

> 🚧 **早期版本（0.0.x），小規模開發中，歡迎一起幫忙。** 請先用在小專案或副本上。
> *Early version, small project, help welcome. Try it on a small project or a copy first.*

---

## 中文

### 這是什麼

Python 好寫，Rust 跑得快。現在可以叫 AI 幫你把 Python 改寫成 Rust，問題是：**AI 說改好了，你怎麼知道它真的對？**

PortGauge 的做法像考試：

```
你的 Python 程式
   │  1. 先記下原本的程式，每一題會答什麼（標準答案）
   ▼
 AI 改寫成 Rust
   │  2. 拿同樣的題目考它，答案要一樣
   ▼
 一樣 → 可以裝回原本的專案        不一樣 → 把錯的地方告訴 AI，重寫
   │  3. 再跑一次你專案原本的測試
   ▼
 過了才換；沒過的，留在原本的 Python
```

### 三個原則

1. **AI 說的不算，考過才算。** 編譯要過、答案要一樣。之後 Python 改了，它會提醒你要重考。
2. **失敗要講出來。** 沒掃到檔案、AI 交白卷，都算錯誤，不會當成通過。
3. **AI 是最後手段。** 能用現成對照表解決的，就不叫 AI，省錢也比較穩。

### 現在能做到哪裡

| 項目 | 狀態 |
|---|---|
| 一個函式一個函式地轉 | ✅ 可以用 |
| 把轉好的裝回原本的 Python 專案 | ✅ 可以用，目前只支援整數、小數、布林、文字和它們的清單 |
| 跑專案原本的測試，比較換前換後 | ✅ 可以用 |
| 整個類別或小模組一起轉 | 🧪 實驗中，指令還沒接好 |
| 叫另一個 AI 專門來找碴 | 🧪 實驗中，指令還沒接好 |
| 用你平常真正在跑的資料來比對 | ⏳ 還沒做 |

### 老實說：目前的成績

- **轉一個公開的小套件**（[inflection](https://github.com/jpvanhal/inflection)，12 個函式）：第一輪全部通過自己出的題，再跑它原本的測試，517 題過 516 題。過程和失敗的那一題都寫在[案例](docs/case_study_inflection/CASE_STUDY.md)裡。
- **整組轉的實驗**（5 個公開專案各挑一段）：過了 3 段，但後來換一批更刁鑽的題目，其中 2 段又找到小差異。這個實驗的程式還沒整理好，先沒放上來。
- **不一定會變快**：同一批 5 段裡，只有 1 段變快。有些反而變慢，因為 Python 和 Rust 之間一直來回，或 Python 底下本來就是很快的 C。

所以現在的建議是：**先試，量過真的變快才換。**

### 安裝

要先有 Python 3.11 以上和 [Rust](https://rustup.rs/)。目前主要在 Windows 上開發。

```
git clone https://github.com/vm6eji6m4/portgauge.git
cd portgauge
python -m pip install -e .
```

要 AI 幫忙的話，另外準備一個能在命令列用的 AI：`claude`（Claude Code）、`agy`（Antigravity），或[你自己指定的指令](portgauge/models/__init__.py)。要把結果裝回專案，還要 [maturin](https://www.maturin.rs/) 和 pytest。

> ⚠️ 用 AI 的時候，**要轉換的程式碼會送給那個 AI**。公司或客戶的程式，請先確認可以送出去。

### 怎麼用

在你的專案資料夾裡（建議先複製一份）：

```
portgauge init                              # 1. 產生設定檔 portgauge.toml，看一下要轉哪個資料夾
portgauge run --adapter claude              # 2. 出題、改寫、考試，最後給一份報告
portgauge hybrid build                      # 3. 把考過的做成可以裝回去的版本
portgauge hybrid check tests                # 4. 跑原本的測試，比較換前換後
```

它不會改你原本的 Python 檔案；要換哪些函式，可以一個一個開關。

第一次用，建議先照[十分鐘教學](docs/TUTORIAL.md)（英文）走一遍，裡面有現成的小範例。

### 歡迎一起幫忙

這是一個人加幾個 AI 做的小專案，規模還很小，也一定還有很多錯。如果你有興趣，這些都很有幫助：

- **拿你的小專案試試看**，不管成功還失敗，都歡迎開 [Issue](https://github.com/vm6eji6m4/portgauge/issues) 告訴我。失敗的例子特別有用。
- **補對照表**：你知道哪裡「Python 和 Rust 看起來一樣，其實不一樣」，歡迎補進 [`semantics.tsv`](portgauge/knowledge/py-rust/semantics.tsv)。
- **熟 Rust 的朋友**：幫忙看 AI 寫出來的 Rust 哪裡可以更好、更快。
- **在 Linux 或 Mac 上試**：我手邊主要是 Windows。

中文、英文都可以。不會寫程式也沒關係，只要告訴我卡在哪一步就很好。

### 誰做的

| 誰 | 做什麼 |
|---|---|
| [vm6eji6m4](https://github.com/vm6eji6m4) | 出想法、定方向、做決定 |
| **Claude**（Anthropic） | 設計、寫程式、測試 |
| **GPT**（OpenAI） | 外部審查、說明文件審稿、取名建議 |
| **Antigravity／Gemini**（Google） | 寫 Rust 草稿、起草部分對照資料，再由程式核對 |

以上是說明用了哪些工具，不代表這些公司參與或背書。

### 授權

MIT。對照表裡引用別人的資料，各自照原本的授權，列在 [THIRD_PARTY.md](THIRD_PARTY.md)。

---

## English

### What it is

Python is quick to write; Rust is quick to run. You can now ask an AI to rewrite one as the other. The problem: **when the AI says it is done, how do you know it is right?**

PortGauge treats it like an exam:

```
Your Python code
   │  1. Record what the original answers for each question (the golden cases)
   ▼
 AI rewrites it in Rust
   │  2. Ask the Rust the same questions; the answers must match
   ▼
 match → can go back into the project      no match → show the AI what differed, try again
   │  3. Run your project's own tests once more
   ▼
 Swap only what passed; everything else stays in Python
```

### Three rules

1. **Nothing is done because an AI said so.** It must compile and give the same answers. If the Python changes later, PortGauge tells you to test again.
2. **Failure is loud.** Zero files scanned or an empty model answer is an error, never a pass.
3. **The AI is the last resort.** Whatever the lookup tables can solve is solved without a model.

### What works today

| Feature | Status |
|---|---|
| Converting function by function | ✅ Works |
| Putting converted functions back into the Python project | ✅ Works; integers, floats, booleans, strings and lists of those only |
| Running the project's own tests before and after | ✅ Works |
| Converting a whole class or small module together | 🧪 Experimental, no command yet |
| A second model that hunts for differences | 🧪 Experimental, no command yet |
| Comparing on the data you really run | ⏳ Not started |

### Results so far, honestly

- **A small public package** ([inflection](https://github.com/jpvanhal/inflection), 12 functions): all passed their golden cases in the first round, then 516 of 517 of the package's original test cases. The process, and the one failure, are in the [case study](docs/case_study_inflection/CASE_STUDY.md).
- **Whole-unit experiment** (one unit from each of 5 public projects): 3 passed, but harder questions later found small differences in 2 of those 3. The code for this experiment is not tidy enough to publish yet.
- **Faster is not guaranteed:** only 1 of those 5 units got faster. Some got slower, because calls kept crossing between Python and Rust, or because the Python was already running fast C underneath.

So for now: **try it, measure it, and switch only if it is really faster.**

### Install

You need Python 3.11+ and [Rust](https://rustup.rs/). Development happens mainly on Windows.

```
git clone https://github.com/vm6eji6m4/portgauge.git
cd portgauge
python -m pip install -e .
```

To use a model you also need a command-line AI: `claude` (Claude Code), `agy` (Antigravity), or [a command of your own](portgauge/models/__init__.py). To put results back into a project you need [maturin](https://www.maturin.rs/) and pytest.

> ⚠️ With a model, **the code being converted is sent to that model**. Check that you are allowed to send it.

### Use

In your project folder (work on a copy first):

```
portgauge init                              # 1. write portgauge.toml; check which folder will be converted
portgauge run --adapter claude              # 2. record questions, convert, test, report
portgauge hybrid build                      # 3. build the functions that passed into a module
portgauge hybrid check tests                # 4. run the original tests before and after
```

Your Python files are never edited, and each swapped function can be switched on or off.

New here? Start with the [ten-minute tutorial](docs/TUTORIAL.md); it comes with a small example.

### Help wanted

This is a small project by one person and a few AIs, and it certainly still has bugs. If it interests you, any of these would help:

- **Try it on a small project of yours** and open an [issue](https://github.com/vm6eji6m4/portgauge/issues), whether it worked or not. Failures are especially useful.
- **Add to the tables:** if you know a place where Python and Rust look the same but are not, add it to [`semantics.tsv`](portgauge/knowledge/py-rust/semantics.tsv).
- **Know Rust well?** Look at what the models write and tell us how it could be better or faster.
- **Try it on Linux or macOS.** Most testing so far is on Windows.

Chinese or English, both are fine. You do not have to write code; telling us which step you got stuck on is already a help.

### Who made it

| Who | What |
|---|---|
| [vm6eji6m4](https://github.com/vm6eji6m4) | Ideas, direction, decisions |
| **Claude** (Anthropic) | Design, code, tests |
| **GPT** (OpenAI) | Outside review, README review, naming suggestions |
| **Antigravity / Gemini** (Google) | Rust drafts, first drafts of some table rows, then checked by program |

This lists the tools used. It does not mean these companies took part or endorse the project.

### License

MIT. Material from others in the knowledge tables keeps its own licence; see [THIRD_PARTY.md](THIRD_PARTY.md).
