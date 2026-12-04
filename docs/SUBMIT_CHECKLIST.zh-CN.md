# Devpost 在线提交清单

**截止:北京时间 2026-12-05 06:00**(太平洋时间 12-04 14:00)。不延期,迟交不收。建议 **12-04 22:00 前**点提交。

表单里的英文内容都在 [`DEVPOST.md`](DEVPOST.md),按下面的顺序复制粘贴。Devpost 的实际栏目名称和顺序可能和这里略有不同,按内容对应即可。表单可以随时「保存草稿」,截止前提交后也还能改。

---

## 第 0 步:提交前准备(先做完再开始填)

- [ ] 已在比赛页面点过「Join Hackathon」报名(报名也是同一时间截止)。
- [ ] 仓库公开:https://github.com/gyf2026/locket,用未登录的浏览器打开能看到。
- [ ] 仓库首页右侧 About 栏显示 **MIT License**(规则要求许可证在这里可见)。
- [ ] 仓库根目录有 `.kiro/` 文件夹(specs、steering、hooks、settings)。
- [ ] 视频已上传 YouTube,可见性是**公开**(不是「不公开列出」),时长少于 3 分钟,用未登录的浏览器能播放。
- [ ] 准备一张封面图(建议 3:2,例如 1500×1000):可以用 `docs/images/console-memories-en.png` 或视频里的标题卡截图。

## 第 1 步:新建项目

1. 打开 https://kiroween.devpost.com,点「Enter a Submission」或「Create project」。
2. 选择「I'm submitting on my own」(单人参赛)。

## 第 2 步:基本信息

| 栏目 | 填什么 | 来源 |
|---|---|---|
| Project name | `Locket` | — |
| Elevator pitch / Tagline | 一句话介绍(130 个字符,在 200 字符限制内) | `DEVPOST.md` → Tagline |
| Thumbnail | 封面图 | 第 0 步准备的图片 |

## 第 3 步:项目介绍(About the project)

整段复制 `DEVPOST.md` 里「About the project」下面的内容,从 `### Inspiration` 到 `### What's next` 结束。这一栏支持 Markdown,小标题会保留。

如果表单把这些拆成了几个单独的栏目,对应关系是:

| 栏目 | 复制哪一节 |
|---|---|
| Inspiration | Inspiration |
| What it does | What it does |
| How we built it | How we built it |
| Challenges we ran into | Challenges we ran into |
| Accomplishments | Accomplishments that we're proud of |
| What we learned | What we learned |
| What's next | What's next |

## 第 4 步:技术与链接

| 栏目 | 填什么 |
|---|---|
| Built with | `DEVPOST.md` → Built with,逐个输入为标签:python, fastapi, faster-whisper, sherpa-onnx, sqlite, mcp, esp32, xiaozhi, tailscale, ollama, kiro |
| Try it out / Links | `https://github.com/gyf2026/locket` |
| Video demo link | YouTube 视频链接 |
| Image gallery(可选) | `docs/images/` 里的截图;也可以加「声纹」「网络接入」页的截图 |

## 第 5 步:比赛专用问题

| 问题 | 填什么 | 来源 |
|---|---|---|
| Category(分类) | **Frankenstein** | — |
| Bonus categories(奖励奖项) | Best Demo 自动参评;发了博客或社交帖子才勾选对应的项并填链接 | `DEVPOST.md` → Bonus categories |
| Code repository URL | `https://github.com/gyf2026/locket` | — |
| How was Kiro used(Kiro 使用说明) | 复制 `DEVPOST.md` 里「How we used Kiro」一节;栏目够长的话贴 [`KIRO.md`](KIRO.md) 全文 | — |
| Testing instructions / login credentials | 复制 `DEVPOST.md` → Testing instructions for judges。不需要账号和密码 | — |
| Pre-existing code / third-party(已有代码和第三方组件) | 复制 `DEVPOST.md` → Pre-existing code and third-party components | — |
| Kiroween 2025 参赛(Ghost of Kiroween Past) | 只有 2025 年也报过名才勾 | — |
| Startup / Student 奖项 | 不适用就不勾 | — |

**不要填**:任何 API Key、Locket 令牌、Tailscale 域名。评委测试不需要这些。

## 第 6 步:可选的奖励奖项

都要在**截止前发布**,并把链接填进表单。

- **博客奖**(2000 Kiro 额度,名额 100 个):在任意第三方平台(Medium、dev.to、知乎专栏等)发一篇公开文章,写 Locket 和 Kiro 的开发过程,**正文里写明「written for the Kiroween 2026 hackathon」**。
- **Social Blitz**(3 个月 Kiro Pro+,5 个名额):在 X、LinkedIn、Instagram 或 TikTok 发帖,**第一个词必须是 `#KiroweenHackathon26`**,写你最喜欢 Kiro 的一点、它怎样改变了你的开发方式。

需要的话我可以起草这两篇。

## 第 7 步:检查并提交

- [ ] 点「Preview」看一遍:标题、封面、视频能播放、链接能打开。
- [ ] 视频链接、仓库链接在未登录的浏览器里都能打开。
- [ ] 分类选的是 Frankenstein。
- [ ] 勾选同意比赛规则和条款。
- [ ] 点「Submit」。提交后页面会显示已提交;到「My projects」里确认状态是 Submitted。
- [ ] 截一张提交成功的页面留底。

## 提交后

- 截止前还可以修改。截止后只能改 Devpost 个人主页上的项目展示,参赛内容不能再改。
- 评审期是 2026-12-16 到 2027-01-29,结果约 2027-02-03 公布。评审期内仓库要保持公开、视频保持可播放、项目能按说明安装运行。
