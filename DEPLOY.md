# HLS-Fly macOS 构建指南

## 快速开始

### 1. 创建 GitHub 仓库

1. 打开 https://github.com/new
2. 仓库名：`HLS-Fly-Mac`（或任意名字）
3. 选择 **Private**（私有仓库，不公开）
4. 不勾选 README / .gitignore / license
5. 点 **Create repository**

### 2. 推送代码

在 **Windows** 上打开 Git Bash 或 PowerShell，执行：

```bash
cd /c/Users/Administrator/Desktop/HLS-Fly-Mac-Build

# 初始化 git
git init
git add .
git commit -m "Initial commit: HLS-Fly macOS version"

# 关联远程仓库（替换成你的仓库地址）
git remote add origin https://github.com/你的用户名/HLS-Fly-Mac.git

# 推送
git branch -M main
git push -u origin main
```

**如果提示输入用户名密码**：
- 用户名：你的 GitHub 用户名
- 密码：需要用 **Personal Access Token**（不是登录密码）
  - 生成方法：GitHub 头像 → Settings → Developer settings → Personal access tokens → Generate new token (classic)
  - 权限勾选：`repo` 全部
  - 复制 token 当密码用

### 3. 触发构建

推送成功后：

1. 打开 https://github.com/你的用户名/HLS-Fly-Mac
2. 点顶部 **Actions** 标签
3. 左侧选 **Build macOS App**
4. 右侧点 **Run workflow** → **Run workflow** 绿色按钮

### 4. 等待构建（约 5~10 分钟）

进度条会显示：
- ✅ Set up Python
- ✅ Install dependencies
- ✅ Build with PyInstaller (Apple Silicon)
- ✅ Build with PyInstaller (Intel)
- ✅ Create DMG
- ✅ Upload artifacts

全部绿色 ✅ 就是成功了。

### 5. 下载产物

1. 点击刚才的 workflow run（绿色 ✅ 那一行）
2. 滚到页面最下方 **Artifacts** 区域
3. 下载：
   - `HLS-Fly-macOS-arm64.zip` - M1/M2/M3 芯片用
   - `HLS-Fly-macOS-x86_64.zip` - Intel 芯片用

解压后得到 `.app` 和 `.dmg` 文件。

---

## 在 Mac 上安装

### 方式 1：直接用 .app

1. 解压 `HLS-Fly-macOS-arm64.zip`（或 x86_64）
2. 把 `HLS-Fly-arm64.app` 拖到"应用程序"文件夹
3. **首次运行**：右键 → 打开（不要双击）
4. 弹出警告 → 点"打开"

### 方式 2：安装 .dmg

1. 双击 `HLS-Fly-arm64.dmg`
2. 拖动图标到 Applications 文件夹
3. 首次运行同上

### 如果提示"已损坏"

在 Mac 终端执行：
```bash
xattr -cr /Applications/HLS-Fly-arm64.app
```

---

## 常见问题

### Q1: Actions 构建失败，提示 "No module named 'tkinter'"

**原因**：GitHub Actions 的 Python 默认不带 Tk。

**解决**：已在 workflow 里加了 `brew install python-tk@3.12`，重新跑一次。

### Q2: 构建成功但 .app 打不开

**原因**：可能缺少播放器。

**解决**：在 Mac 上先装播放器：
```bash
brew install mpv
```

### Q3: 想同时支持 M1 和 Intel，但只想下载一个文件

**方案**：打 Universal Binary（体积翻倍）

修改 `.github/workflows/build-macos.yml`，把两次 `--target-arch` 改成：
```yaml
--target-arch=universal2
```

### Q4: 想改 App 图标

把你的图标（PNG 格式，至少 1024x1024）放到 `assets/tubiao/tubiao.png`，重新推送触发构建。

### Q5: 想改 App 名字

修改 workflow 里的 `--name="HLS-Fly"` 改成你想要的名字。

---

## 本地测试（不用 Actions）

如果你有 Mac，可以本地打包：

```bash
# 1. 装依赖
pip3 install pyinstaller requests rsa pycryptodome urllib3 pillow

# 2. 打包
pyinstaller --onefile --windowed \
  --name="HLS-Fly" \
  --target-arch=arm64 \
  HLS-Fly_play_mac.py

# 产物在 dist/HLS-Fly.app
```

---

## 文件清单

```
HLS-Fly-Mac-Build/
├── .github/workflows/build-macos.yml  ← GitHub Actions 配置
├── assets/tubiao/                     ← 图标（可选）
├── HLS-Fly_play_mac.py                ← 主程序
├── .gitignore                         ← Git 忽略规则
├── README.md                          ← 项目说明
└── DEPLOY.md                          ← 本文件
```

---

## 下一步

1. ✅ 推送到 GitHub
2. ✅ 触发 Actions 构建
3. ✅ 下载 .app 到 Mac
4. ✅ 安装播放器 `brew install mpv`
5. ✅ 运行测试

有问题随时问。
