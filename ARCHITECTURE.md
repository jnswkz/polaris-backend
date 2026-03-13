# Tài liệu Kiến trúc Hệ thống: HCMC Smart Routing (Enterprise Scale)

**Version:** 1.0
**Mục tiêu:** Xây dựng hệ thống định tuyến (Routing Engine) cho toàn TP.HCM, xử lý dữ liệu trực tiếp dưới Database (PostgreSQL/pgRouting), tích hợp bản đồ nhiệt giao thông tĩnh (POIs) và thời tiết động (Weather API).

---

## 1. Tech Stack (Công nghệ sử dụng)
* **Cơ sở dữ liệu (Database):** PostgreSQL 16 + PostGIS 3.4 + pgRouting 3.4 (Chạy qua Docker).
* **Data Ingestion (Nạp dữ liệu):** `osm2pgsql` hoặc `osm2po` (để parse file `.osm.pbf` 250MB thành Graph Table).
* **Backend Framework:** FastAPI (Python 3.10+).
* **Background Worker:** `APScheduler` (Python) chạy ngầm mỗi 15 phút.
* **Frontend:** HTML/CSS thuần + Leaflet.js + GeoJSON.

---

## 2. Thiết kế Cơ sở dữ liệu (Database Schema)

Sau khi nạp dữ liệu bản đồ bằng tool, chúng ta sẽ có bảng chính là `ways` (mạng lưới đường) và tạo thêm các trường/bảng sau:

### 2.1. Bảng `ways` (Mạng lưới giao thông)
Bảng này chứa hàng triệu đoạn đường của TP.HCM. Cần thêm các cột để lưu trọng số kẹt xe:
* `gid` (INT): ID đoạn đường (Primary Key).
* `source` (INT), `target` (INT): Node bắt đầu và kết thúc (Dùng cho thuật toán đồ thị).
* `length_m` (FLOAT): Chiều dài vật lý của đoạn đường (tính bằng mét).
* `the_geom` (GEOMETRY): Hình học tuyến đường (Dùng để vẽ lên bản đồ).
* `base_penalty` (FLOAT): Điểm kẹt xe tĩnh (Tính dựa trên khoảng cách tới các POI trường học, chợ...).
* `dynamic_cost` (FLOAT): Chi phí thực tế cuối cùng = length_m + (base_penalty * weather_multiplier).

### 2.2. Bảng `system_status` (Trạng thái hệ thống thời gian thực)
Lưu trữ trạng thái thời tiết để Frontend hiển thị và Backend tính toán.
* `id` (INT): Luôn = 1 (Chỉ lưu 1 dòng duy nhất).
* `last_update` (TIMESTAMP): Thời gian cập nhật gần nhất.
* `weather_main` (VARCHAR): Trạng thái thời tiết (VD: 'Rain', 'Clear', 'Clouds').
* `weather_desc` (VARCHAR): Mô tả chi tiết (VD: 'Mưa rào nhẹ').
* `traffic_multiplier` (FLOAT): Hệ số nhân kẹt xe (VD: 1.0, 1.5, 2.0).

---

## 3. Quy trình Xử lý Không gian (Spatial Processing Pipeline)

### Bước 1: Trích xuất POIs (Điểm thu hút giao thông)
Hệ thống sẽ dùng PostGIS để lọc ra tọa độ tâm (Centroid) của các khu vực dễ kẹt xe:
* **Education:** amenity IN ('university', 'college', 'school')
* **Market:** amenity IN ('marketplace')
* **Residential:** building IN ('apartments', 'residential')

### Bước 2: Thuật toán Distance-Decay (Viết bằng SQL Functions)
Thay vì vòng lặp Python chậm chạp, ta dùng SQL để cập nhật `base_penalty` cho toàn bộ hàng triệu đoạn đường cực kỳ nhanh:

    -- Công thức logic giả mã (Pseudocode) chạy trong PostgreSQL:
    UPDATE ways w
    SET base_penalty = 
        GREATEST(0, MAX_PENALTY * (1 - (ST_Distance(w.the_geom, poi.the_geom) / MAX_RADIUS)))
    FROM pois poi
    WHERE ST_DWithin(w.the_geom, poi.the_geom, MAX_RADIUS);

*(Quy định: MAX_PENALTY = 5000, MAX_RADIUS = 500m)*

---

## 4. Background Worker (Hệ thống Cập nhật Động)

Script `weather_worker.py` chạy ngầm bằng `APScheduler` mỗi 15 phút:
1. Gọi API: api.openweathermap.org/data/2.5/weather
2. Đọc field `weather[0].main`.
3. Áp dụng Rule-based Logic:
   * Nếu `main == 'Rain'` hoặc `Thunderstorm`: multiplier = 2.5 (Kẹt xe nghiêm trọng).
   * Nếu `main == 'Drizzle'`: multiplier = 1.5 (Kẹt xe nhẹ).
   * Khác (Clear, Clouds): multiplier = 1.0 (Bình thường).
4. Thực thi SQL: Cập nhật bảng `system_status`.
5. Thực thi SQL: Cập nhật lại cột `dynamic_cost` trong bảng `ways`: 
   UPDATE ways SET dynamic_cost = length_m + (base_penalty * [multiplier]);

---

## 5. API Tìm đường (Routing Engine Endpoint)

**Endpoint:** POST /api/route
**Payload:** {"origin": [lat, lon], "destination": [lat, lon]}

**Luồng xử lý:**
1. Tìm Node gần nhất với `origin` và `destination` bằng hàm `ST_ClosestPoint` của PostGIS.
2. Gọi hàm pgRouting gốc cực kỳ tối ưu:

    SELECT seq, node, edge, cost, agg_cost, w.the_geom 
    FROM pgr_astar(
        'SELECT gid as id, source, target, dynamic_cost AS cost, dynamic_cost AS reverse_cost, 
         st_x(st_startpoint(the_geom)) as x1, st_y(st_startpoint(the_geom)) as y1,
         st_x(st_endpoint(the_geom)) as x2, st_y(st_endpoint(the_geom)) as y2 FROM ways',
        :start_node, :end_node, directed := false, heuristic := 2
    ) JOIN ways w ON edge = w.gid;

3. Gom nhóm `the_geom` thành một chuỗi `GeoJSON LineString` và trả về cho Frontend.

---

## 6. Frontend Giao diện (Leaflet)
* Xóa toàn bộ logic chặn vùng (Boundary constraints).
* Thêm một Dashboard nhỏ góc phải hiển thị: 
  * "Trạng thái thành phố: Đang Mưa"
  * "Hệ số kẹt xe đang áp dụng: x2.5"
  * "Cập nhật lúc: 14:05 PM".