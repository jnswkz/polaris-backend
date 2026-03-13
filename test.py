import osmnx as ox
import networkx as nx

# 1. Load đồ thị đã lưu từ bước trước
print("Đang tải đồ thị...")
G = ox.load_graphml('vnu_campus.graphml')

# 2. Xác định tọa độ (Latitude, Longitude)
# Tọa độ giả định của KTX Khu A
origin_point = (10.8782, 106.8063) 
# Tọa độ giả định của khu trung tâm Làng Đại học / UIT
destination_point = (10.8700, 106.8031)

# Chuyển đổi tọa độ GPS thành Node ID thực tế trên đồ thị
# Lưu ý: OSMnx nhận tham số X là Longitude, Y là Latitude
print("Đang tìm các Node gần nhất...")
orig_node = ox.distance.nearest_nodes(G, X=origin_point[1], Y=origin_point[0])
dest_node = ox.distance.nearest_nodes(G, X=destination_point[1], Y=destination_point[0])

# 3. Chạy thuật toán tìm đường (A* / Dijkstra)
# Tham số weight='length' nghĩa là tối ưu hóa quãng đường ngắn nhất
print("Đang tính toán tuyến đường...")
try:
    route = nx.shortest_path(G, orig_node, dest_node, weight='length')
    print(f"Đã tìm thấy tuyến đường đi qua {len(route)} nodes!")
    
    # 4. Trực quan hóa tuyến đường
    fig, ax = ox.plot_graph_route(G, route, route_color='yellow', route_linewidth=4, node_size=10, bgcolor='#111111')
    # Nó sẽ hiển thị một cửa sổ pop-up với đường đi màu vàng nổi bật
    
except nx.NetworkXNoPath:
    print("Không thể tìm thấy đường đi giữa hai điểm này (có thể do đường một chiều hoặc đồ thị bị đứt gãy).")