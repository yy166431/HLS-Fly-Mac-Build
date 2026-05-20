# HLS-Fly macOS 版本

HLS-Fly v2.0.0 的 macOS 客户端，通过 GitHub Actions 自动构建。

## 功能特性

- ✅ 卡密登录验证
- ✅ 动态 token + relay_config 服务端下发
- ✅ 支持 mpv / IINA / VLC 播放器
- ✅ Tkinter GUI 界面
- ✅ 响应签名验证（HMAC）
- ❌ 无反调试（macOS 版精简）
- ❌ 无自动更新（macOS 版精简）
- ❌ 无系统托盘（macOS 版精简）

## 服务器配置

- **卡密服务**: `http://159.75.14.193:5000`
- **直播源服务**: `http://159.75.14.193:8088`
- **App ID**: `kuniu_forwarder`

## 本地运行（开发）

### 依赖

```bash
# 安装 Homebrew（如果没有）
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"

# 安装 Python 依赖
pip3 install requests rsa pycryptodome urllib3

# 安装播放器（任选其一）
brew install mpv          # 推荐
# 或下载 IINA.app / VLC.app
```

### 运行

```bash
python3 HLS-Fly_play_mac.py
```

## GitHub Actions 自动构建

### 使用步骤

1. **创建 GitHub 仓库**（公开或私有均可）

2. **推送代码**
   ```bash
   cd HLS-Fly-Mac-Build
   git init
   git add .
   git commit -m "Initial commit"
   git branch -M main
   git remote add origin https://github.com/你的用户名/HLS-Fly-Mac.git
   git push -u origin main
   ```

3. **触发构建**
   - 方式 1：推送代码到 `main` 分支自动触发
   - 方式 2：GitHub 网页 → Actions → Build macOS App → Run workflow

4. **下载产物**
   - Actions 页面 → 点击最新的 workflow run
   - 下方 Artifacts 区域下载：
     - `HLS-Fly-macOS-arm64` (M1/M2/M3 芯片)
     - `HLS-Fly-macOS-x86_64` (Intel 芯片)

### 构建产物

每次构建会生成：
- `HLS-Fly-arm64.app` - Apple Silicon 版本
- `HLS-Fly-x86_64.app` - Intel 版本
- `HLS-Fly-arm64.dmg` - Apple Silicon 安装包
- `HLS-Fly-x86_64.dmg` - Intel 安装包

## 安装使用

### 方式 1：直接运行 .app

1. 下载对应架构的 `.app` 文件
2. 解压后拖到"应用程序"文件夹
3. 首次运行：右键 → 打开（绕过"身份不明的开发者"提示）

### 方式 2：安装 .dmg

1. 双击 `.dmg` 文件
2. 拖动 HLS-Fly 图标到 Applications 文件夹
3. 首次运行同上

### 首次运行注意

macOS 会提示"无法验证开发者"，解决方法：
1. 系统设置 → 隐私与安全性 → 找到 HLS-Fly → 点"仍要打开"
2. 或终端执行：`xattr -cr /Applications/HLS-Fly.app`

## 播放器要求

App 需要外部播放器，请至少安装一个：

```bash
# mpv（推荐，命令行）
brew install mpv

# IINA（推荐，GUI）
brew install --cask iina

# VLC
brew install --cask vlc
```

## 文件结构

```
HLS-Fly-Mac-Build/
├── .github/
│   └── workflows/
│       └── build-macos.yml    # GitHub Actions 配置
├── assets/
│   └── tubiao/                # 图标资源
├── HLS-Fly_play_mac.py        # 主程序
├── .gitignore
└── README.md
```

## 与 Windows 版本的差异

| 功能 | Windows | macOS |
|------|---------|-------|
| 反调试 | ✅ 5层 | ❌ 无 |
| 自动更新 | ✅ | ❌ |
| 系统托盘 | ✅ | ❌ |
| 单实例锁 | ✅ Mutex | ❌ |
| 播放器 | PotPlayer | mpv/IINA/VLC |
| 设备ID | winreg | IOPlatformUUID |
| 加壳保护 | VMProtect | 无 |

## 安全机制（保留）

- ✅ 动态 access_token（5段格式 + nonce）
- ✅ 服务端下发 relay_config（Referer/TTL/UA）
- ✅ 响应 HMAC 签名验证
- ✅ Token 80秒时效检查
- ✅ EXE 完整性 hash 上报（macOS 版也会上报 .app 的 hash）

## 故障排查

### 1. 提示"无法打开"
```bash
xattr -cr /Applications/HLS-Fly.app
```

### 2. 找不到播放器
```bash
which mpv
which iina-cli
which vlc
```
至少一个有输出才行。

### 3. 网络连接失败
检查服务器 `159.75.14.193:5000` 和 `:8088` 是否可访问。

### 4. 卡密验证失败
确认卡密未过期、未被封禁、未超设备数。

## 开发者

- 原 Windows 版本：HLS-Fly v2
- macOS 移植：精简版（自用）
- 构建方式：GitHub Actions + PyInstaller

## License

内部使用，不对外分发。
