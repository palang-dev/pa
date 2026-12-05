def scan_csv(data, out_stats):
    if len(out_stats) != 5:
        return -1
    n = len(data)
    if n == 0:
        for k in range(5):
            out_stats[k] = 0
        return 0
    rows = 0
    fields = 0
    quoted = 0
    max_len = 0
    payload = 0
    cur_len = 0
    state = 0  # 0:start, 1:unquoted, 2:quoted, 3:after_quote
    row_has_data = False
    i = 0
    while i < n:
        b = data[i]
        if state == 0:
            if b == 34:
                state = 2
                quoted += 1
                row_has_data = True
            elif b == 44:
                fields += 1
                row_has_data = True
            elif b == 13 or b == 10:
                if b == 13 and i + 1 < n and data[i + 1] == 10:
                    i += 1
                if row_has_data:
                    fields += 1
                    rows += 1
                    row_has_data = False
            else:
                state = 1
                cur_len = 1
                row_has_data = True
        elif state == 1:
            if b == 44:
                fields += 1
                payload += cur_len
                if cur_len > max_len:
                    max_len = cur_len
                cur_len = 0
                state = 0
            elif b == 13 or b == 10:
                if b == 13 and i + 1 < n and data[i + 1] == 10:
                    i += 1
                fields += 1
                payload += cur_len
                if cur_len > max_len:
                    max_len = cur_len
                cur_len = 0
                rows += 1
                row_has_data = False
                state = 0
            else:
                cur_len += 1
        elif state == 2:
            if b == 34:
                state = 3
            else:
                cur_len += 1
        else:
            if b == 34:
                cur_len += 1
                state = 2
            elif b == 44:
                fields += 1
                payload += cur_len
                if cur_len > max_len:
                    max_len = cur_len
                cur_len = 0
                state = 0
            elif b == 13 or b == 10:
                if b == 13 and i + 1 < n and data[i + 1] == 10:
                    i += 1
                fields += 1
                payload += cur_len
                if cur_len > max_len:
                    max_len = cur_len
                cur_len = 0
                rows += 1
                row_has_data = False
                state = 0
            else:
                return -1
        i += 1
    if state == 2:
        return -1
    if row_has_data:
        fields += 1
        payload += cur_len
        if cur_len > max_len:
            max_len = cur_len
        rows += 1
    out_stats[0] = rows
    out_stats[1] = fields
    out_stats[2] = quoted
    out_stats[3] = max_len
    out_stats[4] = payload
    return 0
