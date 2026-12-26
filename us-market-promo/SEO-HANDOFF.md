# 美股日报（jialu.amt.land）SEO + 分享卡片 交接说明

适用对象：Kopi 服务器 / 负责「美股日报」定时任务的程序员
文件：`inject_seo_and_sitemap.py`（Python 3 标准库即可运行；生成 1200×630 分享图需要 Pillow：`pip install pillow`）

## 现状（2026-12-26 检查线上页面）

- 8 个语种页面都有正确的 `<html lang>`，但全部缺少：canonical、hreflang、meta description、og:*、twitter:*、JSON-LD。
- `https://jialu.amt.land/sitemap.xml`、`/robots.txt`、`/us-market-latest*.html` 都是 404。
- 归档里 12/01–12/23 只有中文版；从 12/24 起才有 8 个语种。脚本会按「当天实际存在的语种」生成 hreflang，不会指向不存在的页面。

## 脚本做什么

对网站根目录里所有 `us-market-YYYYMMDD.html`（中文）和 `us-market-YYYYMMDD-<lang>.html`（en/ja/ko/es/id/th/vi）：

1. 在 `</head>` 前插入一个带标记的区块（`<!-- seo-inject:start -->` … `<!-- seo-inject:end -->`）：
   canonical、当天存在的各语种 hreflang + x-default（有英文版时指向英文版）、meta description（取页面自己的导语 `.dek`）、
   og:title / og:description / og:url / og:type / og:image（1200×630）、og:locale、twitter:card=summary_large_image、NewsArticle JSON-LD。
   重复运行只会替换这个区块，不会重复插入；区块以外的内容（AdSense、样式、脚本、语言切换栏）逐字节不变。如果生成器以后自己输出了 canonical / og 等标签，脚本不会再重复添加。
2. 生成 `sitemap.xml`（含 xhtml:link hreflang 互链）和 `robots.txt`（如果已有 robots.txt，只补一行 Sitemap，不覆盖原内容）。
3. 生成固定入口页 `us-market-latest.html`（中文）和 `us-market-latest-en/-ja/-ko/-es/-id/-th/-vi.html`，自动跳到最新一期对应语种（该语种缺失时退回中文）。这些页面标记 noindex，canonical 指向最新一期。
4. 为每一期生成分享图 `og-us-market-YYYYMMDD.png`（数据取自页面内嵌的 tapeItems；已存在的图不会重画，除非加 `--force-og`）。

可选参数：`--archive` 同时给归档页 `us-market.html` 加 canonical/description/OG；`--dry-run` 只报告不写入；`--og-days N` 只给最近 N 期画分享图；`--base-url` 默认 https://jialu.amt.land。
退出码：0 正常；1 出错；2 完成但有警告（会打印 WARNING 行）。

## 第 1 步：放到服务器并先试跑

```bash
# 把脚本放到服务器，例如 /opt/us-market/
# 先备份网站根目录（把 WEBROOT 换成 jialu.amt.land 实际的根目录）
cp -a "$WEBROOT" "$WEBROOT.bak-$(date +%Y%m%d)"

# 只报告、不写入
python3 /opt/us-market/inject_seo_and_sitemap.py "$WEBROOT" --archive --dry-run

# 正式执行
python3 /opt/us-market/inject_seo_and_sitemap.py "$WEBROOT" --archive
```

检查：
```bash
curl -s https://jialu.amt.land/us-market-20261224-en.html | grep -E 'canonical|hreflang|og:image|twitter:card'
curl -sI https://jialu.amt.land/sitemap.xml
curl -sI https://jialu.amt.land/robots.txt
curl -sI https://jialu.amt.land/og-us-market-20261224.png
curl -s  https://jialu.amt.land/us-market-latest-ja.html | grep refresh
```
如果 sitemap.xml / robots.txt 仍是 404，检查 nginx 是否把这两个路径指到了别处。

## 第 2 步：接到每日「美股日报」定时任务末尾

在生成脚本写完当天全部语种文件之后，追加一行（失败不影响日报本身发布，但要记日志）：

```bash
python3 /opt/us-market/inject_seo_and_sitemap.py "$WEBROOT" --archive >> /var/log/us-market-seo.log 2>&1
```

如果日报是 crontab 里的一条命令，可以写成：

```cron
# 示例：原有生成命令 && 后处理
30 6 * * 2-6  cd /path/to/generator && python3 generate_us_market.py && python3 /opt/us-market/inject_seo_and_sitemap.py "$WEBROOT" --archive >> /var/log/us-market-seo.log 2>&1
```
（具体时间和路径以服务器上现有的美股日报任务为准。）

脚本可重复运行，所以即使某天生成器重新生成了页面、把注入的区块覆盖掉，下一次运行也会补回来。

## 第 3 步：提交给搜索引擎

1. Google Search Console：添加资源 `jialu.amt.land`（网域资源用 DNS TXT 验证，或网址前缀资源用 HTML 文件验证），在「站点地图」提交 `https://jialu.amt.land/sitemap.xml`。可用「网址检查」抽查英文、日文、韩文页面，确认 Google 读到了 hreflang。
2. Bing Webmaster Tools：可以直接从 Google Search Console 导入站点，然后提交同一个 sitemap。也可用 IndexNow 在每天生成后推送新 URL。
3. Naver Search Advisor（韩国）：添加 `https://jialu.amt.land`，验证后在「요청 > 사이트맵 제출」提交 sitemap，并对 `/us-market-latest-ko.html` 做一次「웹 페이지 수집」。
4. 分享卡片预览：用 X 的链接预览、Telegram、LINE、WhatsApp 各发一次 `us-market-latest-en.html`，确认出现大图卡片（卡片图更新后，平台可能缓存旧图）。

## 本地测试记录（2026-12-26）

- 下载了归档中全部 18 期、25 个页面 + 归档页到本地副本运行：退出码 0，25 个页面全部注入，无警告。
- 第二次运行：0 个文件变化，全部文件 md5 一致（幂等）。
- 每个页面去掉注入区块后与原文件完全一致；AdSense 脚本和 `<style>` 未变。
- sitemap.xml 通过 XML 解析，共 26 个 URL；12/24 的 8 个语种互相 hreflang 链接。
- 8 个 latest 页面都指向 20261224 对应语种。
- 分享图 1200×630 PNG，18 期都生成成功。
