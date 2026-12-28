# PortGauge

[![Built with Claude](https://img.shields.io/badge/Built%20with-Claude-D97757?logo=anthropic&logoColor=white)](https://claude.com/claude-code)
[![Reviewed by GPT](https://img.shields.io/badge/Reviewed%20by-GPT-412991)](https://openai.com/)
[![Rust drafts by Antigravity](https://img.shields.io/badge/Rust%20drafts%20by-Antigravity%20%28Gemini%29-4285F4)](https://antigravity.google/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green)](LICENSE)

> **讓 AI 幫你把 Python 改成 Rust。改得對不對，用測試來考，不是 AI 說了算。**
>
> *Let AI help port your Python to Rust, and check the result with tests instead of taking the AI's word for it.*

**[中文](#中文) ｜ [English](#english)**

> 🚧 **早期版本（0.0.x），小規模開發中，歡迎一起幫忙。** 請先用在小專案或副本上。
> *Early release (0.0.x), developed on a small scale. Help is welcome. Please try it on a small project or a copy first.*

---

## 中文

### 這是什麼

Python 好寫，Rust 常常跑得比較快。現在可以叫 AI 幫你把 Python 改寫成 Rust，問題是：**AI 說改好了，你怎麼知道它真的對？**

PortGauge 的做法像考試：

```
你的 Python 程式
   │  1. 先拿很多題目問原本的程式，記下它每一題怎麼答（比對用）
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

1. **AI 說的不算，考過才算。** 編譯要過，考過的每一題答案都要一樣。之後 Python 改了，它會提醒你要重考。
   不過考過只代表「考過的題目」一樣，不保證每一種情況都一樣，所以題目要出得夠刁鑽。
2. **失敗要講出來。** 沒掃到檔案、AI 交白卷，都算錯誤，不會當成通過。
3. **AI 是最後手段。** 能用現成對照表解決的，就不叫 AI，省錢也比較穩。

### 現在能做到哪裡

| 項目 | 狀態 |
|---|---|
| 一個函式一個函式地轉 | ✅ 可以用 |
| 把轉好的裝回原本的 Python 專案 | ✅ 可以用，目前只支援整數、小數、布林、文字和它們的清單 |
| 跑專案原本的測試，比較換前換後 | ✅ 可以用 |
| 整個類別或小模組一起轉（`portgauge run`） | 🧪 新功能，專案要有測試 |
| 叫 AI 再出一批刁鑽的題目，找出差異後修 | 🧪 新功能，包在 `portgauge run` 裡 |
| 用你平常真正在跑的資料來比對、測速（`record`／`shadow`／`speed --real`） | 🧪 新功能，只支援沒有副作用的函式 |
| 每個函式各自量快慢，建議哪幾個值得換 | 🧪 新功能 |
| 整支程式比對：同樣的參數和檔案給原版和改寫版各跑一次，看輸出、結束碼、寫出的檔案一不一樣（`portgauge app`） | 🧪 新功能 |
| 完全不叫 AI，一句一句查表改寫（`python -m portgauge.adapters.python_src.sentence`） | 🔬 實驗中，目前只會很單純的寫法 |

### 老實說：目前的成績

- **轉一個公開的小套件**（[inflection](https://github.com/jpvanhal/inflection)，12 個函式）：第一輪全部通過自己出的題，再跑它原本的測試，517 題過 516 題。過程和失敗的那一題都寫在[案例](docs/case_study_inflection/CASE_STUDY.md)裡。
- **整個類別或小模組一起轉的實驗**（5 個公開專案各挑一段）：過了 3 段，但後來換一批更刁鑽的題目，其中 2 段又找到小差異。當時的流程現在整理成 `portgauge run`。
- **不一定會變快**：同一批 5 段裡，只有 1 段變快。有些反而變慢，因為 Python 和 Rust 之間一直來回，或 Python 底下本來就是很快的 C。

- **拿真實在跑的資料比**（一個小模組）：8,791 次呼叫，答案 0 次不同；但只有一個函式明顯變快（1.71 秒變 0.07 秒），有些反而更慢。

- **不叫 AI、只查表的實驗**：86 條規則，90 個例子（45 個該會的、45 個該拒絕的）全對。但拿三個沒看過的公開模組來考，只有 0%、2%、12% 的句子查得到；遇到不會的，它會留下 `todo!()` 並列出來，不會亂猜。離實用還很遠，放上來是想讓大家看到真實的進度。
- **自己出的題全過，不代表真的對**：我們用同一套做法寫了一支文件檢查工具，自己做的測試檔全部通過；換成 74 份辦公軟體附的真檔，好檔裡有 47 份被誤判。修好之後，真檔也成了固定的考題。所以請務必拿你真正在用的資料再考一次。
- **「正確」的標準變嚴了**（12-29）：我們做了一批故意寫錯或作弊的改寫版來考自己，發現舊版有漏洞，例如把原本的 Python 偷叫回來用也會過。現在題目被改過、題數不夠、偷用原版、沒有試過刁鑽題目，都不會說「正確」。舊版說過正確的，請用新版再跑一次。
- **考官自己也要考**（12-29）：另一個 AI 工作階段做了 5 個改寫版，各藏一個錯，再加 1 個完全正確的。不靠 AI 出題時，第一次 5 個只抓到 2 個。補強出題方式後換 5 個新的再考一次，5 個都抓到，正確的那個沒被誤擋；其中一個只靠一題才抓到，很險。**題數只有 5，不代表什麼錯都抓得到。** 考完之後又修了審查時找到的幾個漏洞，修完沒有再考。
- **通過時會列出沒測到什麼**：例如某個參數只給過整數、某個函式從沒報過錯。這份清單請一定要看。

所以現在的建議是：**先試，一個函式一個函式量，真的變快才換。**

### 真的在用的案例

一個語音轉文字工具裡的三個函式，轉好、考過後已經換上（Python 原版留著當後路）。每個資料夾裡有原版、Rust 版和一行重跑驗證的指令：

| 函式 | 做什麼 | 20,000 題差異 | 變快多少 |
|---|---|---|---|
| [`compare`](examples/real/compare/) | 比對校對前後的文字 | 0 | 很明顯（長文 3.2 秒變 0.046 秒） |
| [`covered_seconds`](examples/real/covered_seconds/) | 算時間軸蓋了幾秒 | 0 | 單看函式快約 3 倍，實際使用幾乎感覺不到 |
| [`in_regions`](examples/real/in_regions/) | 判斷時間點在不在區段內 | 0 | 實際使用沒有變快（原本就只有一行） |

另外，我們自己每天在用的十多支小工具（照片整理、搜尋索引、備份、紀錄檔整理等），也已經照「答案一樣才換、Python 版留著當後路」這個原則改成 Rust。那些是 AI 整支重寫、再逐題比對，不是用 `portgauge run` 一鍵轉的。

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

**整組轉**（一個模組、一個類別或一個函式一起轉；專案要有 pytest 測試，電腦要有 maturin）：

```
portgauge run 模組名 --adapter claude        # 用你的測試記下答案、改寫、考試、找碴、修、量速度、給建議
portgauge record -- python app.py           # 選用：記下你平常真正傳進去的參數（只留在本機）
portgauge speed 模組名 --real                # 用這些真實參數，每個函式各量快慢
portgauge shadow -- python app.py           # 照常跑原本的 Python，旁邊同時比 Rust 版答案一不一樣
portgauge app --original python tool.py --port tool.exe --cases cases.json   # 整支程式比對，題目檔格式看 portgauge/core/app.py
```

目標也可以寫成 `模組名:類別名`；專案用自己的虛擬環境時加 `--python <那個 python>`。`record` 和 `shadow` 只支援沒有副作用的函式，每個行程最多記前 20000 次呼叫。

**一個函式一個函式轉**（可以裝回原專案，逐個開關）：

```
portgauge init                              # 1. 產生設定檔 portgauge.toml，看一下要轉哪個資料夾
portgauge run --per-function --adapter claude   # 2. 出題、改寫、考試，最後給一份報告
portgauge hybrid build                      # 3. 把考過的做成可以裝回去的版本
portgauge hybrid check tests                # 4. 跑原本的測試，比較換前換後
```

它不會改你原本的 Python 檔案。轉好的函式可以一個一個開或關，決定哪些用 Rust 跑、哪些照舊用 Python 跑。

第一次用，建議先照[十分鐘教學](docs/TUTORIAL.md)（英文）走一遍，裡面有現成的小範例。

### 歡迎一起幫忙

這是一個人加幾個 AI 做的小專案，現在只是小規模製作，也一定還有很多錯。如果你願意一起做，從很小的事開始就很有幫助：

- **拿你的小專案試試看**，不管成功、失敗，還是卡在哪一步，都歡迎開 [Issue](https://github.com/vm6eji6m4/portgauge/issues) 告訴我。失敗的例子特別有用。
- **補對照表**：你知道哪裡「Python 和 Rust 看起來一樣，其實不一樣」，歡迎補進 [`semantics.tsv`](portgauge/knowledge/py-rust/semantics.tsv)。
- **熟 Rust 的朋友**：幫忙看 AI 寫出來的 Rust 哪裡可以更好、更快。
- **在 Linux 或 macOS 上試**：我手邊主要是 Windows。

中文、英文都可以。不會寫 Rust 也沒關係，願意試、願意說，就是很大的幫忙。

### 誰做的

| 誰 | 做什麼 |
|---|---|
| [vm6eji6m4](https://github.com/vm6eji6m4) | 出想法、定方向、做決定 |
| **Claude**（Anthropic） | 設計、寫程式、測試 |
| **GPT**（OpenAI） | 外部審查、說明文件審稿、取名建議 |
| **Antigravity／Gemini**（Google） | 寫 Rust 草稿、起草部分對照資料，再由程式核對 |

以上是說明用了哪些工具，不代表這些公司參與或背書。

### 授權

MIT，著作權屬 vm6eji6m4。對照表裡引用別人的資料，各自照原本的授權，列在 [THIRD_PARTY.md](THIRD_PARTY.md)。

#### 用到別人的程式與資料

PortGauge 本身沒有執行期相依套件。對照表裡有些短的對照條目取自下列公開來源（授權已對過各倉庫的授權檔）：

| 專案 | 作者／擁有者 | 授權 | 連結 |
|---|---|---|---|
| PyO3 guide（型別轉換表） | PyO3 Project and Contributors | MIT OR Apache-2.0 | https://github.com/PyO3/pyo3 |
| ndarray for NumPy users | ndarray developers | MIT OR Apache-2.0 | https://github.com/rust-ndarray/ndarray |
| py2many | py2many contributors | MIT | https://github.com/py2many/py2many |
| rust-to-python | John Hagen | MIT | https://github.com/johnthagen/rust-to-python |
| RustTraining, python-book | Microsoft Corporation | CC-BY-4.0（文件文字；該倉庫為 MIT 與 CC-BY-4.0 雙授權） | https://github.com/microsoft/RustTraining |

每一筆的來源網址、授權與筆數見 [THIRD_PARTY.md](THIRD_PARTY.md)。不代表這些專案認可本專案。

---

## English

### What it is

Python is quick to write; Rust is often quicker to run. You can now ask an AI to rewrite one as the other. The problem: **when the AI says it is done, how do you know it is right?**

PortGauge treats it like an exam:

```
Your Python code
   │  1. Run the original on many inputs and record its outputs (the golden cases)
   ▼
 AI rewrites it in Rust
   │  2. Run the Rust version on the same inputs; its outputs must match
   ▼
 match → can go back into the project      no match → show the AI what differed, try again
   │  3. Run your project's own tests once more
   ▼
 Swap only what passed; everything else stays in Python
```

### Three rules

1. **Nothing is done because an AI said so.** It must compile and give the same output on every recorded case. If the Python changes later, PortGauge tells you to test again.
   Passing means the recorded cases match. It is not a proof for every possible input, so the cases need to be tough ones.
2. **Failure is loud.** Scanning no files or getting an empty AI response counts as an error, never as a pass.
3. **The AI is the last resort.** PortGauge tries its lookup tables first and calls an AI model only when they are not enough.

### What works today

| Feature | Status |
|---|---|
| Converting function by function | ✅ Works |
| Putting converted functions back into the Python project | ✅ Works; integers, floats, booleans, strings and lists of those only |
| Running the project's own tests before and after | ✅ Works |
| Converting a whole class or small module together (`portgauge run`) | 🧪 New; the project needs tests |
| A second round of tricky inputs written by the model, then repair | 🧪 New; part of `portgauge run` |
| Comparing and timing on the data you really run (`record` / `shadow` / `speed --real`) | 🧪 New; functions without side effects only |
| Timing each function and saying which are worth switching on | 🧪 New |
| Comparing whole programs: same arguments and files for both, then output, exit code and written files must match (`portgauge app`) | 🧪 New |
| Rewriting statement by statement from a table, with no AI at all (`python -m portgauge.adapters.python_src.sentence`) | 🔬 Experiment; only very simple code so far |

### Results so far, honestly

- **A small public package** ([inflection](https://github.com/jpvanhal/inflection), 12 functions): all passed their golden cases in the first round, then 516 of 517 of the package's original test cases. The process, and the one failure, are in the [case study](docs/case_study_inflection/CASE_STUDY.md).
- **Converting a whole class or small module** (one from each of 5 public projects): 3 passed, but tougher test inputs later found small differences in 2 of those 3. That flow is now `portgauge run`.
- **Faster is not guaranteed:** only 1 of those 5 got faster. Some got slower, because calls kept crossing between Python and Rust, or because the Python was already running fast C underneath.

- **On real calls** (one small module): 8,791 calls, 0 different answers; but only one function got much faster (1.71 s to 0.07 s) and some got slower.

- **The no-AI, table-only experiment:** 86 rules, and all 90 examples (45 it should convert, 45 it should refuse) come out right. On three public modules it had never seen, the table covered only 0%, 2% and 12% of the statements. What it cannot convert stays a `todo!()` and is listed; it does not guess. This is far from practical, and is here so you can see where it really stands.
- **Passing your own tests is not enough:** we wrote a document checker the same way, and it passed every test file we had made. Then we tried 74 real files that ship with an office suite, and 47 good ones were misjudged. After the fix, those real files became part of the tests. So please check again with the data you really use.
- **"Correct" is now harder to get** (Dec 29): we tested PortGauge itself with conversions that were wrong or cheating on purpose, and the old version let some through, for example one that quietly called the original Python. Now a build is not called correct when the questions were changed or are missing, when it uses the original, or when no hard inputs were tried. If an older version said "correct", please run it again.
- **The examiner gets examined too** (Dec 29): a separate AI session made 5 conversions with one hidden mistake each, plus 1 that was right. With questions made without a model, the first exam caught only 2 of 5. After we improved how questions are made, a new set of 5 was caught in full and the right one was not rejected; one of the five was caught by a single question, so it was close. **Five is a small number; this does not mean every mistake is caught.** The gaps found in the review were fixed afterwards, and the exam was not repeated.
- **A pass now says what was not tested:** for example, that a parameter was only ever an integer, or that no question made a function raise an error. Please read that list.

So for now: **try it, measure function by function, and switch only what is really faster.**

### Real cases in use

Three functions of a speech-to-text tool, converted, tested and switched on (the Python originals stay as a fallback). Each folder has the original, the Rust version and a one-line command to re-check it:

| Function | What it does | Differences in 20,000 inputs | Speed |
|---|---|---|---|
| [`compare`](examples/real/compare/) | compares text before and after proofreading | 0 | much faster (long text: 3.2 s to 0.046 s) |
| [`covered_seconds`](examples/real/covered_seconds/) | seconds covered on a timeline | 0 | about 3x on the function alone, not noticeable in use |
| [`in_regions`](examples/real/in_regions/) | is a time inside a region | 0 | no noticeable gain in use (it was one line already) |

Besides these, a dozen or so small tools we use every day (photo sorting, search indexes, backup, log rotation and so on) have moved to Rust under the same rule: switch only when the answers match, and keep the Python version as a fallback. Those were rewritten whole by an AI and then compared case by case, not converted with one `portgauge run`.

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

**Whole unit** (a module, a class or a function converted together; the project needs pytest tests, and you need maturin):

```
portgauge run mymodule --adapter claude     # record from your tests, convert, test, search for differences, repair, time, advise
portgauge record -- python app.py           # optional: keep the arguments you really pass (stays on your machine)
portgauge speed mymodule --real             # time each function on those real calls
portgauge shadow -- python app.py           # the original answers; the Rust build is compared alongside
portgauge app --original python tool.py --port tool.exe --cases cases.json   # compares whole programs; the case file is described in portgauge/core/app.py
```

The target can also be `module:ClassName`; add `--python <interpreter>` if the project has its own environment. `record` and `shadow` are for functions without side effects and keep at most the first 20000 calls of each process.

**Function by function** (goes back into the project, with a switch per function):

```
portgauge init                              # 1. write portgauge.toml; check which folder will be converted
portgauge run --per-function --adapter claude   # 2. record cases, convert, test, report
portgauge hybrid build                      # 3. build the functions that passed into a module
portgauge hybrid check tests                # 4. run the original tests before and after
```

Your Python files are never edited. You can switch each converted function on or off to choose whether the Rust or the Python version runs.

New here? Start with the [ten-minute tutorial](docs/TUTORIAL.md); it comes with a small example.

### Help wanted

This is a small project by one person and a few AIs, and it certainly still has bugs. If you would like to join in, even something small helps:

- **Try it on a small project of yours** and open an [issue](https://github.com/vm6eji6m4/portgauge/issues), whether it worked, failed, or got stuck somewhere. Failures are especially useful.
- **Add to the tables:** if you know a place where Python and Rust look the same but are not, add it to [`semantics.tsv`](portgauge/knowledge/py-rust/semantics.tsv).
- **Know Rust well?** Look at what the models write and tell me how it could be better or faster.
- **Try it on Linux or macOS.** I mainly have Windows.

Chinese or English, both are fine. You do not need to know Rust; trying it and telling me what happened is already a big help.

### Who made it

| Who | What |
|---|---|
| [vm6eji6m4](https://github.com/vm6eji6m4) | Ideas, direction, decisions |
| **Claude** (Anthropic) | Design, code, tests |
| **GPT** (OpenAI) | Outside review, README review, naming suggestions |
| **Antigravity / Gemini** (Google) | Rust drafts, first drafts of some table rows, then checked by program |

This lists the tools used; it does not imply that the companies behind them are involved in or endorse the project.

### License

MIT, copyright vm6eji6m4. Material from others in the knowledge tables keeps its own licence; see [THIRD_PARTY.md](THIRD_PARTY.md).

#### Other people's work used here

PortGauge has no runtime dependencies. Some rows in the knowledge tables are short mapping entries taken from these public sources (licences checked against each repository's licence files):

| Project | Author / owner | Licence | Link |
|---|---|---|---|
| PyO3 guide (type conversion tables) | PyO3 Project and Contributors | MIT OR Apache-2.0 | https://github.com/PyO3/pyo3 |
| ndarray for NumPy users | ndarray developers | MIT OR Apache-2.0 | https://github.com/rust-ndarray/ndarray |
| py2many | py2many contributors | MIT | https://github.com/py2many/py2many |
| rust-to-python | John Hagen | MIT | https://github.com/johnthagen/rust-to-python |
| RustTraining, python-book | Microsoft Corporation | CC-BY-4.0 (documentation text; the repository is dual MIT and CC-BY-4.0) | https://github.com/microsoft/RustTraining |

Per-row source URLs, licences and counts are in [THIRD_PARTY.md](THIRD_PARTY.md). No endorsement by these projects is implied.
