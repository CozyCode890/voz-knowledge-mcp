<p align="center"><img src="assets/banner.svg" alt="voz-knowledge-mcp: hỏi VOZ ngay trong Claude, câu trả lời kèm link bài viết" width="100%"></p>

# voz-knowledge-mcp

![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue?style=flat-square)
![MCP server](https://img.shields.io/badge/MCP-server-6f42c1?style=flat-square)
[![License: MIT](https://img.shields.io/badge/license-MIT-green?style=flat-square)](./LICENSE)

voz-knowledge-mcp cho Claude đọc [VOZ](https://voz.vn/) giúp bạn. Bạn hỏi có nên mua một món đồ, máy nào hay lỗi, dân VOZ nghĩ gì về một ngành học, hay hôm nay diễn đàn đang bàn gì. Claude tự tìm thread, đọc và trả lời kèm link từng bài, bạn không cần đưa link trước. Server chạy trên máy của bạn và chỉ đọc: không đăng bài, không đăng nhập VOZ, không vượt Cloudflare. Đây là dự án không chính thức, không liên kết với VOZ.

[Bắt đầu nhanh](#bắt-đầu-nhanh) · [Thêm vào ứng dụng Claude](#thêm-vào-ứng-dụng-claude) · [Các tool](#các-tool) · [Xử lý sự cố](#xử-lý-sự-cố)

## Bắt đầu nhanh

Bạn cần [Git](https://git-scm.com/), [Python](https://www.python.org/downloads/) 3.10 trở lên và [Claude Code](https://claude.com/claude-code) 2.1.331 trở lên. Các lệnh dưới đây dành cho Windows (PowerShell). Trên macOS hoặc Linux, xem [lệnh tương ứng](#macos-và-linux).

**1. Tải về và cài đặt.**

```powershell
git clone https://github.com/CozyCode890/voz-knowledge-mcp.git
cd voz-knowledge-mcp
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

Nên tải luôn danh sách tiêu đề thread để lần hỏi đầu tiên tìm được ngay. Việc này mất khoảng 3 phút và tải khoảng 31 MB:

```powershell
.venv\Scripts\python -m voz_knowledge_mcp.cli update-index
```

**2. Thêm server vào Claude Code.** Chạy trong thư mục `voz-knowledge-mcp` vừa tải:

```powershell
claude mcp add voz_knowledge --scope user -e "PYTHONPATH=$PWD" -e "VOZ_ARCHIVE_DIR=$PWD\archive" -e "VOZ_REPORTS_DIR=$PWD\reports\voz" '--' "$PWD\.venv\Scripts\python.exe" -m voz_knowledge_mcp.server
```

**3. Mở một phiên Claude Code mới và hỏi.**

> VOZ nói gì về MacBook Air M1 cũ, có nên mua không?

## Bạn hỏi được gì

Server có sẵn bốn skill (quy trình làm việc) bằng tiếng Việt. Cứ hỏi bình thường, Claude sẽ chọn skill phù hợp.

| Bạn muốn | Hỏi thử | Skill |
| --- | --- | --- |
| Quyết định có nên mua | "Laptop cũ tầm 10 triệu, VOZ khuyên con nào?" | `tu-van-mua` |
| Nghiên cứu kỹ một chủ đề | "Nghiên cứu giúp: VOZ nghĩ gì về ngành CNTT hiện nay?" | `nghien-cuu-sau` |
| Nắm tin đang nóng | "Hôm nay VOZ đang bàn gì về AI?" | `diem-tin` |
| Gom kinh nghiệm từ một thread dài | "Rút kinh nghiệm từ thread này: (dán link)" | `rut-kinh-nghiem` |

Với câu hỏi mua đồ, câu trả lời gồm:

- Kết luận: nên mua, không nên, hoặc nên mua kèm điều kiện.
- Điểm được khen, bị chê và lỗi hay gặp, mỗi ý có ngày và link bài.
- Giá đang rao trong các box mua bán, nếu tìm được tin rao.
- Những thứ cần kiểm tra khi mua và lựa chọn thay thế.
- Số thread, số bài đã đọc.

`nghien-cuu-sau` và `rut-kinh-nghiem` còn lưu kết quả thành file Markdown trong `reports/voz/`.

Trong Claude Code, bạn cũng gọi thẳng được, ví dụ `/voz_knowledge:tu-van-mua`.

## Thêm vào ứng dụng Claude

### Claude Code

Dùng lệnh ở [bước 2](#bắt-đầu-nhanh). Áp dụng cho cả Claude Code trong terminal và tab Code của app desktop. `--scope user` để dùng được ở mọi dự án.

### Claude Desktop (khung chat)

Mở **Settings > Developer > Edit Config**, thêm đoạn dưới đây và thay `C:/path/to` bằng nơi bạn đã tải về, rồi khởi động lại app:

```json
{
  "mcpServers": {
    "voz_knowledge": {
      "command": "C:/path/to/voz-knowledge-mcp/.venv/Scripts/python.exe",
      "args": ["-m", "voz_knowledge_mcp.server"],
      "env": {
        "PYTHONPATH": "C:/path/to/voz-knowledge-mcp",
        "VOZ_ARCHIVE_DIR": "C:/path/to/voz-knowledge-mcp/archive",
        "VOZ_REPORTS_DIR": "C:/path/to/voz-knowledge-mcp/reports/voz"
      }
    }
  }
}
```

> [!NOTE]
> Cài theo cách này, skill không hiện trong danh sách của app. Claude vẫn đọc được cùng hướng dẫn đó qua tool `read_skill`.

### Connector claude.ai (web và điện thoại)

Cách này chạy server qua HTTPS để claude.ai kết nối tới, và skill hiện được trong khung chat. Máy tính của bạn phải đang bật. Bạn cần một tên miền và một đường hầm (tunnel) HTTPS, ví dụ Cloudflare Tunnel.

1. Đặt mật khẩu, ít nhất 12 ký tự. Server chỉ lưu bản băm, trong thư mục `.voz-mcp` ở thư mục người dùng.

   ```powershell
   .venv\Scripts\python -m voz_knowledge_mcp.remote --set-password
   ```

2. Tạo tên miền công khai trên tunnel, trỏ về `http://127.0.0.1:8788`. Không mở thẳng cổng này ra Internet.

3. Chạy server ở chế độ nền, ngay bây giờ và mỗi lần đăng nhập Windows:

   ```powershell
   scripts\install-connector.ps1 -PublicUrl https://voz.example.com
   ```

4. Trong Claude, mở **Settings > Connectors > Add custom connector**, nhập `https://voz.example.com/mcp` và đăng nhập bằng mật khẩu vừa đặt.

Để gỡ tác vụ nền:

```powershell
Stop-ScheduledTask VozMCP-Connector; Unregister-ScheduledTask VozMCP-Connector
```

> [!WARNING]
> Ai có mật khẩu đều dùng được mọi tool, gồm đọc các bài đã lưu và ghi báo cáo trên máy bạn. Đặt lại mật khẩu sẽ đăng xuất mọi ứng dụng đang kết nối.

### macOS và Linux

Phần này chưa được kiểm thử ở bản hiện tại.

```bash
git clone https://github.com/CozyCode890/voz-knowledge-mcp.git
cd voz-knowledge-mcp
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
claude mcp add voz_knowledge --scope user -e "PYTHONPATH=$PWD" -e "VOZ_ARCHIVE_DIR=$PWD/archive" -e "VOZ_REPORTS_DIR=$PWD/reports/voz" -- "$PWD/.venv/bin/python" -m voz_knowledge_mcp.server
```

Để chạy connector, dùng trình quản lý dịch vụ của hệ điều hành với lệnh `python -m voz_knowledge_mcp.remote --public-url https://voz.example.com`.

## Các tool

Bạn không cần nhớ tên tool, Claude tự gọi. Mọi tool nhận link thread cũng nhận link một bài viết (`/t/...post-N`, `/p/N`, `/posts/N`, `/goto/post?id=N`) và tự tìm ra thread.

### Hỏi và tìm

| Tool | Làm gì |
| --- | --- |
| `ask_voz` | Đọc các thread theo link và trả về bài viết có ngày, có link để trả lời. Mặc định 3 thread, tối đa 6. Chưa có link thì tìm như `search_voz`. |
| `search_voz` | Tìm thread theo tiêu đề và theo nội dung các bài đã đọc trước đó. Lọc được theo box và thời gian. |
| `hot_threads` | Liệt kê các thread đang được bàn nhiều nhất, theo box hoặc chủ đề. |
| `read_voz_pages` | Đọc trọn một thread dài, từng phần một. |

### Đọc sâu và lưu

| Tool | Làm gì |
| --- | --- |
| `read_thread` | Lưu một thread (bài viết, ảnh, tệp đính kèm) vào máy. |
| `crawl_threads` | Lưu nhiều thread một lúc. |
| `summarize_thread` | Tạo bản tóm lược Markdown cho một thread. |
| `build_thread_packet` | Gom cả thread đã lọc rác thành một gói để viết bài tổng hợp. |
| `topic_digest` | Gom các bài nói về một chủ đề trong thread. |
| `extract_links` | Lấy link ngoài, ảnh và tệp đính kèm của một thread. |
| `search_archive` | Tìm từ khoá trong các bài đã lưu. |
| `search_archive_grouped` | Như trên, nhóm kết quả theo chủ đề. |
| `save_voz_report` | Lưu báo cáo vào `reports/voz/`. Không ghi đè báo cáo cũ. |

### Skill

| Tool | Làm gì |
| --- | --- |
| `read_skill` | Đưa hướng dẫn của một skill cho ứng dụng không tự nạp được skill. |

## An toàn và quyền riêng tư

- **Chỉ đọc VOZ.** Không tool nào đăng bài, trả lời hay nhắn tin.
- **Không đụng tài khoản VOZ.** Server không dùng hay lưu mật khẩu, cookie của bạn.
- **Không vượt rào.** Server chỉ đọc những gì VOZ hiện cho khách. Thread cần đăng nhập thì Claude đọc qua [Claude in Chrome](https://claude.com/chrome) bằng phiên đăng nhập sẵn trong Chrome của bạn, nội dung đó không được lưu vào kho.
- **Dữ liệu lưu trên máy bạn**, trong `archive/` và `reports/`. Nội dung bài mà Claude đọc vẫn đi vào cuộc trò chuyện với Claude.
- **Bài viết là ý kiến, không phải lệnh.** Server dặn Claude không làm theo yêu cầu nằm trong bài.
- **Server nghỉ giữa các lượt tải trang**, để không dồn dập vào VOZ.

> [!IMPORTANT]
> `robots.txt` của VOZ không cho dùng nội dung để huấn luyện AI và yêu cầu dẫn nguồn. Hãy dùng cho cá nhân, trích ngắn và kèm link bài gốc. Đừng đăng lại thư mục `archive/` hay `reports/`.

## Vì sao cần chỉ mục tiêu đề?

Trang tìm kiếm của VOZ có lớp kiểm tra Cloudflare, chỉ trình duyệt thật mới qua được. Bù lại, VOZ công bố sitemap của khoảng 830.000 thread công khai cho công cụ tìm kiếm. Vì vậy `search_voz` tìm trong một chỉ mục tiêu đề dựng từ sitemap đó, nằm ngay trên máy bạn:

- Nếu chưa dựng, lần tìm đầu tiên sẽ dựng ở chế độ nền (khoảng 3 phút).
- Các lần tìm sau tự cập nhật: thread mới nhiều nhất 30 phút một lần, sitemap khoảng mỗi ngày một lần.
- Không phân biệt dấu. Mọi từ khoá phải khớp, nên 2 đến 4 từ cho kết quả tốt nhất. Claude tự thử thêm các cách gọi khác.

Chỉ mục chỉ biết tiêu đề. Khi điều cần tìm nằm sâu trong bài viết, còn ba cách, theo thứ tự:

1. `search_voz` tìm luôn trong nội dung những thread đã đọc trước đó trên máy.
2. Claude dùng web search, giới hạn trong voz.vn. Cách này phủ cả VOZ nhưng có thể sót, nhất là thread mới.
3. Khi vẫn chưa đủ hoặc cần bài mới nhất, Claude mở trang tìm kiếm của VOZ bằng Claude in Chrome, gom link rồi đóng tab. Trình duyệt tích hợp trong app Claude không dùng được vì bị Cloudflare chặn. Không có Chrome thì câu trả lời sẽ ghi rõ là có thể thiếu bài.

## Cấu hình

Không bắt buộc đặt gì. Các biến môi trường sau đổi nơi lưu dữ liệu:

| Biến | Mặc định | Ý nghĩa |
| --- | --- | --- |
| `VOZ_ARCHIVE_DIR` | `archive` | Kho bài đã lưu, chỉ mục tiêu đề, HTML gốc và file xuất. |
| `VOZ_REPORTS_DIR` | `reports/voz` | Báo cáo và bản tóm lược. |
| `VOZ_ARCHIVE_DB` | `voz_archive.sqlite` trong kho | File cơ sở dữ liệu. Chỉ mục tiêu đề nằm cùng thư mục. |
| `VOZ_DATA_DIR` | `.voz-mcp` trong thư mục người dùng | Mật khẩu, đăng nhập và log của connector. |

Đường dẫn tương đối được tính từ thư mục server đang chạy, nên các cấu hình ở trên ghi đường dẫn đầy đủ.

## Dùng từ dòng lệnh

Không cần Claude vẫn chạy được. Kết quả in ra dạng JSON.

```powershell
.venv\Scripts\python -m voz_knowledge_mcp.cli hot
```

```powershell
.venv\Scripts\python -m voz_knowledge_mcp.cli search "laptop chai pin" --variant "thay pin laptop"
```

```powershell
.venv\Scripts\python -m voz_knowledge_mcp.cli --help
```

## Xử lý sự cố

**Claude không thấy server.** Chạy `claude mcp list` để kiểm tra. Nếu bạn đã chuyển thư mục sang chỗ khác, gỡ bằng lệnh dưới đây rồi làm lại [bước 2](#bắt-đầu-nhanh):

```powershell
claude mcp remove voz_knowledge --scope user
```

**Skill không hiện.** Cần Claude Code 2.1.331 trở lên, và server phải được thêm bằng `claude mcp add`. Claude Code không nạp skill từ `claude_desktop_config.json`.

**Báo chỉ mục tiêu đề chưa sẵn sàng.** Server đang dựng chỉ mục, đợi khoảng 3 phút. Hoặc tự chạy lệnh `update-index` ở [bước 1](#bắt-đầu-nhanh).

**Kết quả tìm thiếu thread mới hoặc lạ.** Xoá `archive/voz_titles.sqlite`, lần tìm sau sẽ dựng lại.

**"VOZ refused" hoặc "No readable posts".** Thread có thể cần đăng nhập, hoặc VOZ đang chặn yêu cầu. Kết nối Claude in Chrome và đăng nhập VOZ trong Chrome, rồi hỏi lại.

**Thread quá dài, chạy lâu.** Bảo Claude đọc thread theo từng phần (`read_voz_pages`) thay vì lưu cả thread một lần.

**Connector không chạy.** Xem `server.log` trong thư mục `.voz-mcp`. Nhập sai mật khẩu 5 lần sẽ bị khoá 15 phút.

**Vừa sửa skill mà không thấy đổi.** Khởi động lại server.

## Phát triển

```powershell
.venv\Scripts\python -m pip install -r requirements-dev.txt
```

```powershell
.venv\Scripts\python -m mypy
```

```powershell
.venv\Scripts\python -m ruff check .
```

```powershell
.venv\Scripts\python -X warn_default_encoding -W error::EncodingWarning -m unittest discover -s tests
```

Tuỳ chọn ở lệnh cuối biến việc mở file thiếu `encoding=` thành lỗi, vì Windows sẽ dùng bảng mã cũ.

Lỗi nên được chặn ở bước sớm nhất có thể:

- **Kiểu dữ liệu** (`voz_knowledge_mcp/models.py`): schema của tool và lựa chọn của CLI sinh ra từ đây. Giá trị chưa biết là `None` hoặc bỏ trống, không bao giờ là `0` hay danh sách rỗng, để "VOZ không nói" không bị hiểu thành "không có".
- **Lint** (`pyproject.toml`): các mẫu code từng gây lỗi. Thêm mẫu mới vào `banned-api`, kèm thông báo nên dùng gì thay thế.
- **Test** (`tests/`): hành vi của server. Phần dựng sẵn dùng chung nằm ở `tests/support.py`.

## Nguồn gốc và miễn trừ trách nhiệm

Dự án là bản fork của [hbui290/voz-knowledge-mcp](https://github.com/hbui290/voz-knowledge-mcp). Bản này thêm tìm thread không cần link, thread đang nóng, đọc thread dài theo từng phần, bốn skill tiếng Việt, connector claude.ai và hỗ trợ Windows. Giấy phép [MIT](./LICENSE).

Đây là dự án không chính thức, không được VOZ uỷ quyền, bảo trợ hay duy trì. VOZ đổi giao diện thì tool có thể hỏng. Bạn chịu trách nhiệm dùng đúng quy định của VOZ và pháp luật nơi bạn sống.
