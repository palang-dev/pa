import math

PI = 3.141592653589793
TWO_PI = 2.0 * PI
DEG_TO_RAD = PI / 180.0
K0 = 0.9996
R = 6378137.0
E = 0.00669438
E2 = E * E
E3 = E2 * E
E_P2 = E / (1.0 - E)
M1 = 1.0 - E / 4.0 - 3.0 * E2 / 64.0 - 5.0 * E3 / 256.0
M2 = 3.0 * E / 8.0 + 3.0 * E2 / 32.0 + 45.0 * E3 / 1024.0
M3 = 15.0 * E2 / 256.0 + 45.0 * E3 / 1024.0
M4 = 35.0 * E3 / 3072.0


def mod_angle(value):
    return (value + PI) % TWO_PI - PI


def zone_number(lat, lon):
    nlon = (lon + 180.0) % 360.0 - 180.0
    if 56.0 <= lat < 64.0 and 3.0 <= nlon < 12.0:
        return 32
    if 72.0 <= lat <= 84.0 and nlon >= 0.0:
        if nlon < 9.0:
            return 31
        if nlon < 21.0:
            return 33
        if nlon < 33.0:
            return 35
        if nlon < 42.0:
            return 37
    return int((nlon + 180.0) / 6.0) + 1


def utm_batch(lats, lons, out_easting, out_northing, out_zones):
    n = len(lats)
    if len(lons) != n or len(out_easting) != n or len(out_northing) != n or len(out_zones) != n:
        return -1
    sin = math.sin
    cos = math.cos
    sqrt = math.sqrt
    for i in range(n):
        lat = float(lats[i])
        lon = float(lons[i])
        lat_rad = lat * DEG_TO_RAD
        lat_sin = sin(lat_rad)
        lat_cos = cos(lat_rad)
        lat_tan = lat_sin / lat_cos
        lat_tan2 = lat_tan * lat_tan
        lat_tan4 = lat_tan2 * lat_tan2
        z = zone_number(lat, lon)
        c_lon_rad = ((z - 1) * 6 - 177) * DEG_TO_RAD
        nn = R / sqrt(1.0 - E * lat_sin * lat_sin)
        c = E_P2 * lat_cos * lat_cos
        a = lat_cos * mod_angle(lon * DEG_TO_RAD - c_lon_rad)
        a2 = a * a
        a3 = a2 * a
        a4 = a3 * a
        a5 = a4 * a
        a6 = a5 * a
        m = R * (M1 * lat_rad - M2 * sin(2.0 * lat_rad) + M3 * sin(4.0 * lat_rad) - M4 * sin(6.0 * lat_rad))
        e_term = a + a3 / 6.0 * (1.0 - lat_tan2 + c) + a5 / 120.0 * (5.0 - 18.0 * lat_tan2 + lat_tan4 + 72.0 * c - 58.0 * E_P2)
        n_term = a2 / 2.0 + a4 / 24.0 * (5.0 - lat_tan2 + 9.0 * c + 4.0 * c * c) + a6 / 720.0 * (61.0 - 58.0 * lat_tan2 + lat_tan4 + 600.0 * c - 330.0 * E_P2)
        northing = K0 * (m + nn * lat_tan * n_term)
        if lat < 0.0:
            northing += 10000000.0
        out_easting[i] = K0 * nn * e_term + 500000.0
        out_northing[i] = northing
        out_zones[i] = z
    return n
