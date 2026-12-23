# 烤盘与资产自包含计划（89 个系统全部用 ehyp 产出）

目标：**不再依赖其他仓库的 GHCR 文件**。
`ghcr.io/easydev-org/easy-hypervisor-os-compat` 自己存放全部资产与全部烤好的安装盘；
`systems/*/*/system.toml` 的 `[artifact]` / `[[extra]]` 只引用本仓库 tag；
`smoke.yml` 用这些盘跑出 **89/89 PASS**。

---

## 0. 现状与差距

已完成的 smoke（run `51220821222`，ehyp main）：86/89 PASS，3 个失败：
`android/blissos`、`illumos/tribblix`、`windows/windows-tiny11core`。
其中 `android/blissos` 已定位为**盘本身有问题**（qemu 烤出的 qcow2 含 57k 个 deflate 压缩簇，
ehyp 的 `disk.rs` 只解 zstd，OVMF 读不出 ESP → 落 EFI Shell）；`tribblix` / `tiny11core` 为偶发，
但重新用 ehyp 烤盘可以一次解决三者的根因。

当前 89 个 manifest 引用 96 个 tag、9 个上游 GHCR 包
（easyvm-linux/bsd/solaris/android/otheros/windows/macos/microvm、easy-vm-filemod）。
需要把它们全部搬进本仓库包，并补上烤盘流水线。

### 关键约束（已核对 ehyp 现状）

ehyp `serve` 的控制面已经支持：`launch`（TOML 或 easyvm 风格字段）、`state`、`stop`、
`screenshot`、`key`、`type`、`click`、`double`、`move`、`hotplug`、`snapshot`/`restore`、
`balloon`、`mem`、`agent`（反向 easyvm-agent 通道）、`GET /api/screen.png`、`GET /api/text`、
`/shared/` HTTP 文件共享（PUT/GET）——**可以完全驱动安装器**。

缺口（决定了我们要写适配层，而不是直接复用旧脚本）：
1. 旧 easyvm-linux 的 Python `install.py` 依赖 `easyvm-client` 的 `AsyncEasyVM`（daemon 命令
   `startrecording`/`stoprecording`、`state.frame`、`compress` 等）——ehyp 没有录音命令，
   `state` 也没有 `frame{width,height}`。
2. 旧 easyvm-bsd/solaris/android/otheros 的 `.walk` DSL 解释器随 easyvm 引擎一起删除了；
   我们只有 `.walk` 文件和参考图。
3. ehyp 没有 `acpi power`/`drag`/`ssh`/`qga` 命令（Haiku 需要 ACPI 关机才能把 BFS 提交；
   `drag` 仅少数桌面需要；ssh/qga 仅后续配置阶段需要，烤盘不需要）。
4. 镜像制备类的 microvm / FileOS 原来直接调用 qemu（easyfsmod 的 appliance 启动），
   需要改成 ehyp 启动 appliance 或直接 `mke2fs -d`。

---

## 1. 阶段一：资产自包含（先落地，保证 smoke 不需要外部 GHCR）

**做法（零下载，registry 内部跨仓库 mount）**：
- 已写好 `scripts/mirror_artifacts.py`：读 `systems/*/*/system.toml` 的所有 ghcr 引用，
  用 `POST /blobs/uploads/?mount=<digest>&from=<src>` 把层直接链接进本仓库包，
  再 PUT 原 manifest（保留 title 注解），回读校验 digest/size，写出 `assets.lock.json`。
  单个 tag 的 dry-run 已验证（`android-blissos-vm`）。
- 已写好 `scripts/push_artifact.py`：把本地文件推成单层 OCI artifact（供后续烤盘/资产使用）。
- 需要：
  1. 跑完 96 个 tag 的 mirror（一个 CI job 或本地 `GITHUB_TOKEN=$(gh auth token) python3 scripts/mirror_artifacts.py`）。
  2. 把 89 个 `system.toml` 的 `ghcr` 从 `ghcr.io/easydev-org/easyvm-*` 批量改写为
     `ghcr.io/easydev-org/easy-hypervisor-os-compat:<原tag>`（tag 保持全局唯一）。
  3. 同时把这些**输入介质**也复制/发布到本仓库包（供阶段二烤盘使用，对应上游 `iso-*` 等 tag）：
     - Linux 12 ISO（+ fedora / opensuse 的 ISO 来源需补齐：现有上游 catalog 没有这两行，
       分别从 easydiskbake 的 fedora-workstation / opensuse 配置或 vendor 官方 URL 定版、记 sha256）；
     - BSD 4 ISO（+ midnightbsd ISO：上游 easyvm-bsd 只有 `iso-midnightbsd` 盘，需要取官方 ISO 重建）；
     - illumos 4 ISO、Android blissos ISO、otheros 9 ISO/磁盘（redox/hurd/haiku/toaru/sculpt/kolibri/aros/9front）；
     - Windows：iso-windows-11 / iso-windows-10 / iso-win11iot-ltsc / iso-server2025 / iso-virtio-win +
       answer-* / easyvm-agent-windows（answer CD 由本仓库脚本重建，见阶段二）；
     - macOS：recovery（Apple 在线获取并缓存到本仓库）、OpenCore boot.img / macos.rom / macos.vars
       （由 pinned OpenCore + OVMF 资产在本仓库构建，见阶段二）；
     - microvm：microvm-bzImage、freebsd-kern.bin、netbsd-MICROVM 及 38 个 rootfs（阶段二自建）。
- 验收：`system.toml` 里 `grep -c easyvm-` 为 0；CI `smoke.yml` permissions 改 `packages: read` 且仍全绿
  （除阶段二待重烤的项）。

---

## 2. 阶段二：ehyp 烤盘基础设施（仓库内，不依赖任何外部 Python 包）

新增 `bake/`：
1. **`bake/ehyp_shim/easyvm/`**：纯内存 HTTP 实现的 `easyvm` 兼容包（无第三方依赖，
   `aiohttp` 可选→用线程池 requests/urllib 或直接同步 urllib），提供：
   `AsyncEasyVM(base=...)`（`launch`/`stop`/`state`/`screenshot`/`click`/`double`/`move`/`key`/`type`/
   `compress`/`agent`）、`Frame`（`png/width/height/read_text/differs_from` 用 PIL+tesseract）、
   `budget`/`StepTimeout`、`progress.step/note`、`SSH` 占位。
   - `launch(disk, args)`：直接生成 ehyp TOML（解析 qemu argv 子集：`-machine`/`-m`/`-smp`/
     `-drive file=`/`-device virtio-*`/pflash/display/network），把外置 `-chardev qga0` 映射为
     `[virtio.serial]`/不需要；把 qemu tap 映射到 ehyp `[network]`（默认 slirp，无需 root）。
   - `state()` 的 `frame` 由 `screenshot()` 懒填充，兼容 mint/mx/nixos 的 1920x1080 等判断。
   - `compress()` 用 `qemu-img convert -S 4096` 或直接 sparse copy（不启动 qemu）。
2. **`bake/walk83.py`**：`.walk` 子集解释器（Python，基于上面的 shim）。
   支持当前 BSD/illumos/Android/otheros `install.walk` 实际用到的动词：
   `boot (machine/args/timeout)`、`disk file/size`、`input ret|text|down|right|tab|spc|...`、
   `click_at x y`、`click x y`、`settle N`、`read name`、`until`/`words`/`mode text`/`rect`/`scale`、
   `repeat max`、`pause`、`type_gap`、`acpi power`（ehyp 加命令或改用 `stop`+flush 说明）、
   `wait_until stopped`、`save`、`stop stop|kill`、`needs`。
   参考图片一并搬入 `systems/<id>/reference/`（来自上游各仓库，共约 25 MB）。
3. **`bake/installer.py`** 统一入口：`python3 -m bake.install <system>` 读取
   `systems/<id>/bake.toml`（新增文件，声明：ISO/介质 tag、磁盘大小、安装驱动类型、超时），
   执行对应驱动，把产出盘（稀疏 raw）压缩为 `.raw.zst` 并发布到本仓库同名 tag（如 `*-ehyp`）。

---

## 3. 阶段三：逐类重新烤盘（ehyp，无 qemu）

| 类别 | 数量 | 烤盘方式（全部跑 ehyp） | 需要做的改动 |
|---|---|---|---|
| Linux 桌面 | 12 (+2 fedora/opensuse) | 移植 `easyvm-linux/*/steps/install.py` 到 `bake/linux/<distro>.py`，用 `ehyp_shim` 替换 import；参考图随仓库；像素点击驱动安装器 → `docs`/`tools` 的磁盘配置 → 发布 | 去掉 `vm.start_recording`/`stop_recording`（无录音则跳过）；`state().frame` 由 shim 补；`tools/disk-config.py` 改为纯文件操作（不依赖 qemu）；`qemu-img convert` 可选，否则 raw+zstd |
| Fedora / openSUSE | 2 | 用 `easydiskbake` 的 Anaconda/YaST 驱动逻辑（只借文本/坐标数据，重写成 ehyp 驱动）；或改用 unattended kickstart/autoyast（更稳，推荐先试 autoyast/kickstart，再回退 GUI） | 补 `iso-fedora-workstation` / `iso-opensuse-leap-16.1` 上游 URL 与 sha256，入 catalog |
| BSD | 5 | 用 `bake/walk83.py` 直接跑搬入的 `install.walk`（freebsd/ghostbsd/netbsd/openbsd/midnightbsd） | midnightbsd 的 install.walk 需从上游 `bsd-midnightbsd-install` 盘反推或补一份（上游 easyvm-bsd 无源码，先取 ISO + 参考 `freebsd` 流程）；UEFI OVMF/BIOS 已由 shim 生成 TOML |
| illumos | 4 | `walk83.py` 跑 4 个 `install.walk`（OpenIndiana/OmniOS/SmartOS/Tribblix）；SmartOS 需要把 answers_json 的 remastered ISO 制作步骤从 `easyvm-solaris/scripts` 搬入 `bake/illumos/smartos_iso.py` | SmartOS ISO 重制（xorriso/python）、Tribblix 偶发失败靠重烤后 8 GiB/OCR 断言复测 |
| Windows | 6 | 把 `easyvm-windows/.github/actions/ehyp-bake`（已 ehyp 化，只依赖 ehyp serve + share + agent）搬入 `bake/windows/`；answer CD 用 `scripts/build-answer.py` + 模板重建；media 取本仓库 iso-* + virtio-win；agent 取本仓库 `easyvm-agent-windows`（或从 easy-hypervisor-agent 构建） | tiny11/tiny11core：先烤 `windows-11`（ehyp），再在 ehyp 启动 Windows-11 + tiny11 的 `build.ps1` 手术 `install.wim` 重建 ISO，再烤盘；Server 2025 用 `build-disk.ps1`（dism 直接应用镜像，无需 Setup） |
| macOS | 3 | 把 `easyvm-macos/.github/actions/ehyp-bake` + `ehyp-upgrade` + `14/steps/{patch_recovery,make-account}.py` + `recovery/launch.sh` 搬入 `bake/macos/`；recovery 用 `scripts/fetch-recovery.py` 直连 Apple；firmware 用 `scripts/build-firmware.py` 从 pinned OpenCore/OVMF 资产构建（资产先入本仓库） | 14 烤盘产出 `macos-14-ehyp`；15/26 走 `ehyp-upgrade` 从 14 升级（已是 ehyp）。耗时 3–8h，单独 workflow，`timeout-minutes: 360` |
| Android | 3 | `walk83.py` 跑 `blissos16/steps/install.walk` 重新烤 blissos（修复本次 deflate/ESP 问题的根本办法：让 ehyp 自己烤，盘就是干净的）；`blissos-vm`/`waydroid` 保留镜像来源但复制到本仓库 | 这次 `android/blissos` 失败很可能正是旧盘烤坏（qemu 写出 deflate 压缩簇）；重烤后 ehyp 直接 PASS |
| otheros | 9 | `walk83.py` 跑 haiku/reactos 的 `install.walk`；其余 7 个为镜像制备：haiku 需 ACPI 关机（见 ehyp 改动）、redox 用 `scripts/assemble-redox-disk.py`、hurd/toaru/sculpt/kolibri/aros/9front 取上游 ISO/镜像后原样放入本仓库 tag（无需安装） | Haiku 关机：给 ehyp 加 `acpi power`（或 shim 用 `key`/`stop` 不可靠，必须 acpi）；其余 6 个“安装”定义为下载+校验+规范化上传 |
| microvm | 38 | 由本仓库 CI 自建：`microvm-bzImage` 用 `kernel.py` 的 pinned 源码构建；Linux rootfs 用 LXC/发行版 rootfs tarball + `mke2fs -d`（不需要 qemu）写盘；Arch 桌面变体按原 `archboot` 思路改成“ehyp 启动 guest 跑 pacman 安装桌面”或 chroot（按可行性择优）；BSD 用上游 MICROVM 内核 + `mke2fs`/`makefs` | 去掉 easyfsmod appliance 的 qemu 启动：mkfs 用 e2fsprogs host 工具；需要 guest 内命令时用 ehyp serve 启动 |
| FileOS（已移出兼容矩阵） | 7 | 复用 `easy-vm-filemod/fileos` 的 builder，但把 `easyfsmod` 的 appliance 启动改为 ehyp（appliance 盘与内核在本仓库）；或在 CI 里直接按 builder 逻辑用 `mke2fs -d` + 文件注入重建 7 个镜像 | 需要把 `easyfsmod` 的 `internal/vm`（qemu launch）替换成 ehyp serve；范围大，列为 P2 |

---

## 4. 阶段四：CI 工作流与顺序

1. `assets.yml`（workflow_dispatch）：
   - 一次性/按需 mirror 上游 tag 到本仓库（`scripts/mirror_artifacts.py`），同时记录 `assets.lock.json`。
2. `bake.yml`（按系统/分组 dispatch，`max-parallel` 控制资源）：
   - 拉本仓库 ISO/介质 → 生成机器 TOML → ehyp serve 驱动安装 → 产出 disk.raw.zst →
     `scripts/push_artifact.py` 发布到 `easy-hypervisor-os-compat:<target-tag>`（默认 tag 与系统同名）。
   - 产出用独立 `*-ehyp` tag 还是覆盖系统 tag：建议**覆盖/统一到 `systems/<id>/system.toml` 引用的 tag**
     （因为 smoke 只认本仓库 tag），旧镜像先保留；每个系统 `bake.toml` 记录源介质 digest 与构建时间。
3. `smoke.yml`：先跑全量 89，用本仓库盘；失败项在 issue #1 记录并回炉重烤。
4. 依赖顺序：
   - P0：assets mirror + `system.toml` 改写（马上可做）。
   - P1：`ehyp_shim` + `walk83.py` + 4 个最痛的验证性烤盘：
     `android/blissos`（验证重烤能修盘）、`illumos/tribblix`、`windows/windows-tiny11core`、`otheros/haiku`（验证 ACPI 关机）。
   - P2：Linux 12、BSD 5、illumos 4、otheros 全量、Windows 4+2、macOS 3。
   - P3：microvm 38 + FileOS 7（镜像构建类）。
   - P4：全量 smoke 89/89 + 清理旧引用（`grep easyvm- → 0`）。

---

## 5. 需要的 ehyp 小改动（建议同步到 easy-hypervisor）

1. **`/api/command {"command":"acpi","what":"power"|"reset"}`**（Haiku 必须 ACPI 关机；与 easyvm 对齐）。
2. （可选）`drag` 命令（部分桌面窗口需要拖拽，Linux/BS 安装器目前未用，macOS 用 key/click 即可）。
3. （可选）`state` 返回 `frame{width,height}`（shim 已可用 screenshot 代替，非必需）。
4. （可选）`startrecording/stoprecording`（烤盘 verdict 不需要；录制只是证据，可跳过）。
5. （必需，长期）qcow2 **deflate** 压缩簇解码（本轮 `android/blissos` 上游盘失败的根因；
   本仓库重烤后不再依赖该盘，但兼容性仓库仍应让 ehyp 能读 qemu 的旧盘）。

---

## 6. 验收标准

- `grep -R "ghcr.io/easydev-org/easyvm-" systems/ scripts/ .github/` 为空（除历史文档/issue 外）。
- 所有 `systems/<id>/bake.toml` 存在，记录源介质与超时；`bake.yml` 可单独重烤任一系统。
- 重烤后 `smoke.yml` 全量 **89/89 PASS**；其中 `android/blissos`、`tribblix`、`tiny11core` 必须通过
  （重烤盘不再有 qemu 写坏的压缩簇/未刷盘问题）。
- 所有产出盘在 `ghcr.io/easydev-org/easy-hypervisor-os-compat` 包内，并写入 `assets.lock.json`
  （tag / digest / size / 源构建 run id）。

---

## 7. Linux 直接提取 rootfs（2026-12-23 起采用）

`bake/linux/rootfs.py` 跳过交互式/自动安装器，直接从发行版安装 ISO 的 live rootfs 生成可启动盘：

1. `xorriso -osirrox -extract` 取出 ISO 内的 rootfs（squashfs / livefs）、`vmlinuz`、`initrd`；
2. `unsquashfs -no-xattrs` 解到目录 → 离线改 `/etc/shadow`（root 和首个普通用户密码 `admin1`）、
   加 `serial-getty@ttyS0` wanted 链接、写 hostname；
3. 把 rootfs 打包成 ext4 镜像（`mke2fs -d`），把 `vmlinuz`/`initrd` 放进 `/boot`；
4. 用 `grub-mkstandalone` 生成带内置 `grub.cfg`（`search --fs-uuid` + `root=UUID=<p2> rootfstype=ext4 ro console=ttyS0`）的
   `BOOTX64.EFI`，做成 512M FAT32 ESP；
5. `sgdisk` 建 GPT + `dd conv=sparse` 拼成 64 GiB sparse `disk.raw`（p1 ESP, p2 ext4）；
6. `scripts/smoke_raw.sh` 用 ehyp 启这块盘验证到 `login:` → `.raw.zst` → `push_artifact.py` →
   再用 `run_one.py` 从 GHCR 拉回验证。

需要按族打 initrd 补丁（`DISTROS` 里逐发行版声明）：

- Ubuntu 系（ubuntu/kubuntu/mint/popos/zorin/pearos…，casper）：initrd 末尾是 zstd 压缩的
  initramfs-tools cpio，`conf/conf.d/default-boot-to-casper.conf` 把 `BOOT=casper`；删掉该 conf 与 casper 脚本，
  用 `cpio` 重打包并 zstd 压缩接回原前缀（`--patch-initrd-casper`）。
- Arch 系（cachyos/endeavour/manjaro，archiso）：initrd 末尾是 xz 压缩的 initcpio cpio，`/config` 里
  `HOOKS=...archiso...`；改成 `EARLYHOOKS="udev"/HOOKS="udev"/LATEHOOKS=""` 再 xz（CRC32、preset 6）重打包
  （`--patch-initrd-arch`）。内核自带 XZ 解码器不接受 CRC64。
- AnduinOS：dracut 通用 initrd，直接吃 `root=UUID=`，无需补丁。
