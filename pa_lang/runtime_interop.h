/* Pa zero-copy memory interop runtime (Python Buffer Protocol + __array_interface__ v3 + DLPack v0.8/v1.0).
 *
 * Compatible with both standard CPython and Stable ABI (Py_LIMITED_API >= 0x030B0000).
 * Included by generated --shared wrappers (pa_wrappers.c) and embedded .paw bridge (runtime_bridge.c).
 */
#ifndef PA_RUNTIME_INTEROP_H
#define PA_RUNTIME_INTEROP_H

#include <limits.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

/* ---- Element type codes (must match paw.py ELEM_CODES and runtime_bridge.c) ---- */
enum {
    PA_ELEM_I32  = 0,
    PA_ELEM_I64  = 1,
    PA_ELEM_U8   = 2,
    PA_ELEM_F32  = 3,
    PA_ELEM_F64  = 4,
    PA_ELEM_BOOL = 5,
    PA_ELEM_U32  = 6,
    PA_ELEM_U64  = 7
};

static const char *const PA_ELEM_NAME[8] = {"i32", "i64", "u8", "f32", "f64", "bool", "u32", "u64"};
static const char *const PA_ELEM_DTYPE[8] = {"int32", "int64", "uint8", "float32", "float64", "bool", "uint32", "uint64"};
static const char *const PA_ELEM_FMT[8] = {"i", "q", "B", "f", "d", "?", "I", "Q"};
static const Py_ssize_t PA_ELEM_SIZE[8] = {4, 8, 1, 4, 8, 1, 4, 8};

/* DLPack dtype codes (kDLInt=0, kDLUInt=1, kDLFloat=2, kDLBool=6) */
static const uint8_t PA_ELEM_DL_CODE[8] = {0, 0, 1, 2, 2, 6, 1, 1};
static const uint8_t PA_ELEM_DL_BITS[8] = {32, 64, 8, 32, 64, 8, 32, 64};

/* Dummy non-NULL aligned storage for 0-length buffer views */
static uint64_t _pa_empty_dummy = 0;

static int _pa_is_little_endian(void) {
    uint16_t x = 1;
    return (*((const uint8_t *)&x) == 1);
}

static void _pa_typestr_for_elem(int32_t elem, char out[8]) {
    char endian = (PA_ELEM_SIZE[elem] == 1) ? '|' : (_pa_is_little_endian() ? '<' : '>');
    char kind = 'i';
    switch (elem) {
    case PA_ELEM_I32: case PA_ELEM_I64: kind = 'i'; break;
    case PA_ELEM_U8: case PA_ELEM_U32: case PA_ELEM_U64: kind = 'u'; break;
    case PA_ELEM_F32: case PA_ELEM_F64: kind = 'f'; break;
    case PA_ELEM_BOOL: kind = 'b'; break;
    default: kind = 'u'; break;
    }
    out[0] = endian;
    out[1] = kind;
    out[2] = (char)('0' + (int)PA_ELEM_SIZE[elem]);
    out[3] = '\0';
}

/* ---- Standard DLPack v0.8 & v1.0 C ABI definitions (no external header needed) ---- */
#define PA_DL_CPU 1
#define PA_DLPACK_FLAG_READ_ONLY (1ULL << 0)
#define PA_DLPACK_FLAG_IS_COPIED (1ULL << 1)

typedef struct {
    uint32_t major;
    uint32_t minor;
} PaDLPackVersion;

typedef struct {
    int32_t device_type;
    int32_t device_id;
} PaDLDevice;

typedef struct {
    uint8_t code;
    uint8_t bits;
    uint16_t lanes;
} PaDLDataType;

typedef struct {
    void *data;
    PaDLDevice device;
    int32_t ndim;
    PaDLDataType dtype;
    int64_t *shape;
    int64_t *strides;
    uint64_t byte_offset;
} PaDLTensor;

typedef struct PaDLManagedTensor {
    PaDLTensor dl_tensor;
    void *manager_ctx;
    void (*deleter)(struct PaDLManagedTensor *self);
} PaDLManagedTensor;

typedef struct PaDLManagedTensorVersioned {
    PaDLPackVersion version;
    void *manager_ctx;
    void (*deleter)(struct PaDLManagedTensorVersioned *self);
    uint64_t flags;
    PaDLTensor dl_tensor;
} PaDLManagedTensorVersioned;

/* ---- PaBuffer: zero-copy owner/view object (Buffer Protocol + __array_interface__ + DLPack) ---- */
typedef struct {
    PyObject_HEAD
    void *data;
    int64_t len;
    int64_t cap;
    int32_t elem;
    int32_t readonly;
    int32_t owns_memory;
    Py_ssize_t exports;
    Py_ssize_t shape[1];
    Py_ssize_t strides[1];
} PaBufferObject;

typedef struct {
    union {
        PaDLManagedTensor legacy;
        PaDLManagedTensorVersioned versioned;
    } m;
    int64_t shape[1];
    int64_t strides[1];
    PyObject *owner;
    void *copied_data;
} PaDLPackExportCtx;

static void _pa_dlpack_ctx_free(PaDLPackExportCtx *ctx) {
    if (!ctx) return;
    if (ctx->copied_data) {
        free(ctx->copied_data);
        ctx->copied_data = NULL;
    }
    if (ctx->owner) {
        PyGILState_STATE g = PyGILState_Ensure();
        ((PaBufferObject *)ctx->owner)->exports--;
        Py_DECREF(ctx->owner);
        PyGILState_Release(g);
        ctx->owner = NULL;
    }
    free(ctx);
}

static void _pa_dlpack_deleter_legacy(PaDLManagedTensor *self) {
    if (self) _pa_dlpack_ctx_free((PaDLPackExportCtx *)self->manager_ctx);
}

static void _pa_dlpack_deleter_ver(PaDLManagedTensorVersioned *self) {
    if (self) _pa_dlpack_ctx_free((PaDLPackExportCtx *)self->manager_ctx);
}

static void _pa_dlpack_cap_dtor_legacy(PyObject *cap) {
    if (PyCapsule_IsValid(cap, "dltensor")) {
        PaDLManagedTensor *m = (PaDLManagedTensor *)PyCapsule_GetPointer(cap, "dltensor");
        if (m && m->deleter) m->deleter(m);
    }
}

static void _pa_dlpack_cap_dtor_ver(PyObject *cap) {
    if (PyCapsule_IsValid(cap, "dltensor_versioned")) {
        PaDLManagedTensorVersioned *m = (PaDLManagedTensorVersioned *)PyCapsule_GetPointer(cap, "dltensor_versioned");
        if (m && m->deleter) m->deleter(m);
    }
}

static int _pa_buf_check_valid(const PaBufferObject *self) {
    if (self->len > 0 && !self->data) {
        PyErr_SetString(PyExc_BufferError, "PaBuffer borrowed view is no longer valid");
        return 0;
    }
    return 1;
}

static void _pa_buf_dealloc(PyObject *obj) {
    PaBufferObject *self = (PaBufferObject *)obj;
    if (self->owns_memory && self->data) {
        free(self->data);
        self->data = NULL;
    }
    PyTypeObject *tp = Py_TYPE(obj);
    freefunc free_fn = (freefunc)PyType_GetSlot(tp, Py_tp_free);
    free_fn(obj);
    Py_DECREF(tp);
}

static PyObject *_pa_buf_repr(PyObject *obj) {
    PaBufferObject *self = (PaBufferObject *)obj;
    void *p = (self->len > 0 && self->data) ? self->data : (void *)&_pa_empty_dummy;
    return PyUnicode_FromFormat(
        "<PaBuffer dtype=%s len=%lld ptr=%p %s>",
        PA_ELEM_DTYPE[self->elem],
        (long long)self->len,
        p,
        self->readonly ? "readonly" : "writable"
    );
}

static int _pa_buf_getbuffer(PyObject *obj, Py_buffer *view, int flags) {
    PaBufferObject *self = (PaBufferObject *)obj;
    if (!_pa_buf_check_valid(self)) return -1;
    if ((flags & PyBUF_WRITABLE) && self->readonly) {
        PyErr_SetString(PyExc_BufferError, "PaBuffer is read-only");
        return -1;
    }
    Py_ssize_t esize = PA_ELEM_SIZE[self->elem];
    if (self->len < 0 || (uint64_t)self->len > (uint64_t)PY_SSIZE_T_MAX / (uint64_t)esize) {
        PyErr_SetString(PyExc_OverflowError, "PaBuffer byte size exceeds Py_ssize_t");
        return -1;
    }
    view->obj = obj;
    Py_INCREF(obj);
    view->buf = (self->len > 0 && self->data) ? self->data : (void *)&_pa_empty_dummy;
    view->itemsize = esize;
    view->len = (Py_ssize_t)self->len * esize;
    view->readonly = self->readonly ? 1 : 0;
    view->ndim = 1;
    view->format = (flags & PyBUF_FORMAT) ? (char *)PA_ELEM_FMT[self->elem] : NULL;
    self->shape[0] = (Py_ssize_t)self->len;
    self->strides[0] = esize;
    view->shape = (flags & PyBUF_ND) ? self->shape : NULL;
    view->strides = (flags & PyBUF_STRIDES) ? self->strides : NULL;
    view->suboffsets = NULL;
    view->internal = NULL;
    self->exports++;
    return 0;
}

static void _pa_buf_releasebuffer(PyObject *obj, Py_buffer *view) {
    (void)view;
    ((PaBufferObject *)obj)->exports--;
}

static Py_ssize_t _pa_buf_sq_length(PyObject *obj) {
    PaBufferObject *self = (PaBufferObject *)obj;
    if (!_pa_buf_check_valid(self)) return -1;
    return (Py_ssize_t)self->len;
}

static PyObject *_pa_buf_read_scalar(const PaBufferObject *self, int64_t idx) {
    const char *p = (const char *)self->data;
    switch (self->elem) {
    case PA_ELEM_I32: return PyLong_FromLong(((const int32_t *)p)[idx]);
    case PA_ELEM_I64: return PyLong_FromLongLong(((const int64_t *)p)[idx]);
    case PA_ELEM_U8:  return PyLong_FromUnsignedLong(((const uint8_t *)p)[idx]);
    case PA_ELEM_U32: return PyLong_FromUnsignedLong(((const uint32_t *)p)[idx]);
    case PA_ELEM_U64: return PyLong_FromUnsignedLongLong(((const uint64_t *)p)[idx]);
    case PA_ELEM_F32: return PyFloat_FromDouble((double)((const float *)p)[idx]);
    case PA_ELEM_F64: return PyFloat_FromDouble(((const double *)p)[idx]);
    case PA_ELEM_BOOL: return PyBool_FromLong(((const uint8_t *)p)[idx] != 0);
    default: Py_RETURN_NONE;
    }
}

static PyObject *_pa_buf_sq_item(PyObject *obj, Py_ssize_t idx) {
    PaBufferObject *self = (PaBufferObject *)obj;
    if (!_pa_buf_check_valid(self)) return NULL;
    if (idx < 0 || idx >= (Py_ssize_t)self->len) {
        PyErr_SetString(PyExc_IndexError, "PaBuffer index out of range");
        return NULL;
    }
    return _pa_buf_read_scalar(self, (int64_t)idx);
}

static PyObject *_pa_type_name_obj(PyObject *o) {
#if PY_VERSION_HEX >= 0x030B0000
    return PyType_GetName(Py_TYPE(o));
#else
    return PyObject_GetAttrString((PyObject *)Py_TYPE(o), "__name__");
#endif
}

static PyObject *_pa_buf_mp_subscript(PyObject *obj, PyObject *key) {
    PaBufferObject *self = (PaBufferObject *)obj;
    if (!_pa_buf_check_valid(self)) return NULL;
    if (PyIndex_Check(key)) {
        Py_ssize_t idx = PyNumber_AsSsize_t(key, PyExc_IndexError);
        if (idx == -1 && PyErr_Occurred()) return NULL;
        if (idx < 0) idx += (Py_ssize_t)self->len;
        if (idx < 0 || idx >= (Py_ssize_t)self->len) {
            PyErr_SetString(PyExc_IndexError, "PaBuffer index out of range");
            return NULL;
        }
        return _pa_buf_read_scalar(self, (int64_t)idx);
    }
    if (PySlice_Check(key)) {
        PyObject *mv = PyMemoryView_FromObject(obj);
        if (!mv) return NULL;
        PyObject *sub = PyObject_GetItem(mv, key);
        Py_DECREF(mv);
        return sub;
    }
    PyObject *tname = _pa_type_name_obj(key);
    if (tname) {
        PyErr_Format(PyExc_TypeError, "PaBuffer indices must be integers or slices, not %U", tname);
        Py_DECREF(tname);
    }
    return NULL;
}

static PyObject *_pa_buf_get_array_interface(PyObject *obj, void *closure) {
    (void)closure;
    PaBufferObject *self = (PaBufferObject *)obj;
    if (!_pa_buf_check_valid(self)) return NULL;
    char ts[8];
    _pa_typestr_for_elem(self->elem, ts);
    void *ptr = (self->len > 0 && self->data) ? self->data : (void *)&_pa_empty_dummy;

    PyObject *d = PyDict_New();
    if (!d) return NULL;

    PyObject *ver = PyLong_FromLong(3);
    PyObject *shape = PyTuple_New(1);
    PyObject *ts_obj = PyUnicode_FromString(ts);
    PyObject *empty_s = PyUnicode_FromString("");
    PyObject *descr_item = PyTuple_New(2);
    PyObject *descr = PyList_New(1);
    PyObject *data_tup = PyTuple_New(2);
    PyObject *ptr_int = PyLong_FromVoidPtr(ptr);
    PyObject *ro_bool = PyBool_FromLong(self->readonly != 0);

    if (!ver || !shape || !ts_obj || !empty_s || !descr_item || !descr || !data_tup || !ptr_int || !ro_bool) {
        Py_XDECREF(ver); Py_XDECREF(shape); Py_XDECREF(ts_obj); Py_XDECREF(empty_s);
        Py_XDECREF(descr_item); Py_XDECREF(descr); Py_XDECREF(data_tup); Py_XDECREF(ptr_int);
        Py_XDECREF(ro_bool); Py_DECREF(d);
        return NULL;
    }

    PyObject *len_obj = PyLong_FromLongLong((long long)self->len);
    if (!len_obj) {
        Py_DECREF(ver); Py_DECREF(shape); Py_DECREF(ts_obj); Py_DECREF(empty_s);
        Py_DECREF(descr_item); Py_DECREF(descr); Py_DECREF(data_tup); Py_DECREF(ptr_int);
        Py_DECREF(ro_bool); Py_DECREF(d);
        return NULL;
    }
    PyTuple_SetItem(shape, 0, len_obj);
    PyTuple_SetItem(descr_item, 0, empty_s);
    Py_INCREF(ts_obj);
    PyTuple_SetItem(descr_item, 1, ts_obj);
    PyList_SetItem(descr, 0, descr_item);
    PyTuple_SetItem(data_tup, 0, ptr_int);
    PyTuple_SetItem(data_tup, 1, ro_bool);

    int ok = (PyDict_SetItemString(d, "version", ver) == 0)
          && (PyDict_SetItemString(d, "shape", shape) == 0)
          && (PyDict_SetItemString(d, "typestr", ts_obj) == 0)
          && (PyDict_SetItemString(d, "descr", descr) == 0)
          && (PyDict_SetItemString(d, "data", data_tup) == 0)
          && (PyDict_SetItemString(d, "strides", Py_None) == 0);

    Py_DECREF(ver); Py_DECREF(shape); Py_DECREF(ts_obj); Py_DECREF(descr); Py_DECREF(data_tup);
    if (!ok) { Py_DECREF(d); return NULL; }
    return d;
}

static PyObject *_pa_buf_get_dtype(PyObject *obj, void *c) {
    (void)c;
    return PyUnicode_FromString(PA_ELEM_DTYPE[((PaBufferObject *)obj)->elem]);
}
static PyObject *_pa_buf_get_shape(PyObject *obj, void *c) {
    (void)c;
    PaBufferObject *self = (PaBufferObject *)obj;
    PyObject *t = PyTuple_New(1);
    if (!t) return NULL;
    PyObject *n = PyLong_FromLongLong((long long)self->len);
    if (!n) { Py_DECREF(t); return NULL; }
    PyTuple_SetItem(t, 0, n);
    return t;
}
static PyObject *_pa_buf_get_itemsize(PyObject *obj, void *c) {
    (void)c;
    return PyLong_FromSsize_t(PA_ELEM_SIZE[((PaBufferObject *)obj)->elem]);
}
static PyObject *_pa_buf_get_nbytes(PyObject *obj, void *c) {
    (void)c;
    PaBufferObject *self = (PaBufferObject *)obj;
    return PyLong_FromLongLong((long long)self->len * (long long)PA_ELEM_SIZE[self->elem]);
}
static PyObject *_pa_buf_get_ptr(PyObject *obj, void *c) {
    (void)c;
    PaBufferObject *self = (PaBufferObject *)obj;
    void *p = (self->len > 0 && self->data) ? self->data : (void *)&_pa_empty_dummy;
    return PyLong_FromVoidPtr(p);
}
static PyObject *_pa_buf_get_readonly(PyObject *obj, void *c) {
    (void)c;
    return PyBool_FromLong(((PaBufferObject *)obj)->readonly != 0);
}
static PyObject *_pa_buf_get_exports(PyObject *obj, void *c) {
    (void)c;
    return PyLong_FromSsize_t(((PaBufferObject *)obj)->exports);
}

static PyObject *_pa_buf_dlpack_device(PyObject *obj, PyObject *args) {
    (void)obj; (void)args;
    PyObject *t = PyTuple_New(2);
    if (!t) return NULL;
    PyTuple_SetItem(t, 0, PyLong_FromLong(PA_DL_CPU));
    PyTuple_SetItem(t, 1, PyLong_FromLong(0));
    return t;
}

static PyObject *_pa_buf_dlpack(PyObject *obj, PyObject *args, PyObject *kwargs) {
    static char *kwlist[] = {"stream", "max_version", "dl_device", "copy", NULL};
    PyObject *stream = Py_None, *max_version = Py_None, *dl_device = Py_None, *copy_obj = Py_None;
    if (!PyArg_ParseTupleAndKeywords(args, kwargs, "|OOOO:__dlpack__", kwlist,
                                     &stream, &max_version, &dl_device, &copy_obj)) {
        return NULL;
    }
    (void)stream;
    PaBufferObject *self = (PaBufferObject *)obj;
    if (!_pa_buf_check_valid(self)) return NULL;

    /* Validate dl_device if requested */
    if (dl_device != Py_None) {
        if (!PySequence_Check(dl_device) || PySequence_Size(dl_device) != 2) {
            PyErr_SetString(PyExc_BufferError, "dl_device must be a (device_type, device_id) 2-tuple");
            return NULL;
        }
        PyObject *d0 = PySequence_GetItem(dl_device, 0);
        PyObject *d1 = PySequence_GetItem(dl_device, 1);
        long dt = d0 ? PyLong_AsLong(d0) : -1;
        long di = d1 ? PyLong_AsLong(d1) : -1;
        Py_XDECREF(d0); Py_XDECREF(d1);
        if (PyErr_Occurred()) return NULL;
        if (dt != PA_DL_CPU || di != 0) {
            PyErr_Format(PyExc_BufferError, "PaBuffer only supports CPU device (1, 0), got (%ld, %ld)", dt, di);
            return NULL;
        }
    }

    int use_versioned = 0;
    if (max_version != Py_None) {
        if (!PySequence_Check(max_version) || PySequence_Size(max_version) != 2) {
            PyErr_SetString(PyExc_TypeError, "max_version must be a (major, minor) tuple");
            return NULL;
        }
        PyObject *m0 = PySequence_GetItem(max_version, 0);
        long maj = m0 ? PyLong_AsLong(m0) : -1;
        Py_XDECREF(m0);
        if (PyErr_Occurred()) return NULL;
        if (maj >= 1) use_versioned = 1;
    }

    int do_copy = 0;
    if (copy_obj != Py_None) {
        int cv = PyObject_IsTrue(copy_obj);
        if (cv < 0) return NULL;
        do_copy = cv;
    }

    if (!do_copy && self->readonly && !use_versioned) {
        PyErr_SetString(PyExc_BufferError,
                        "Cannot export readonly PaBuffer via legacy DLPack without max_version >= (1, 0)");
        return NULL;
    }

    PaDLPackExportCtx *ctx = (PaDLPackExportCtx *)calloc(1, sizeof(PaDLPackExportCtx));
    if (!ctx) return PyErr_NoMemory();

    void *export_ptr = NULL;
    if (do_copy) {
        size_t nbytes = (size_t)self->len * (size_t)PA_ELEM_SIZE[self->elem];
        ctx->copied_data = malloc(nbytes > 0 ? nbytes : 1);
        if (!ctx->copied_data) {
            free(ctx);
            return PyErr_NoMemory();
        }
        if (nbytes > 0 && self->data) memcpy(ctx->copied_data, self->data, nbytes);
        export_ptr = ctx->copied_data;
        ctx->owner = NULL;
    } else {
        export_ptr = (self->len > 0 && self->data) ? self->data : (void *)&_pa_empty_dummy;
        Py_INCREF(obj);
        self->exports++;
        ctx->owner = obj;
    }

    ctx->shape[0] = self->len;
    ctx->strides[0] = 1;

    PaDLTensor t;
    t.data = export_ptr;
    t.device.device_type = PA_DL_CPU;
    t.device.device_id = 0;
    t.ndim = 1;
    t.dtype.code = PA_ELEM_DL_CODE[self->elem];
    t.dtype.bits = PA_ELEM_DL_BITS[self->elem];
    t.dtype.lanes = 1;
    t.shape = ctx->shape;
    t.strides = ctx->strides;
    t.byte_offset = 0;

    PyObject *cap = NULL;
    if (use_versioned) {
        ctx->m.versioned.version.major = 1;
        ctx->m.versioned.version.minor = 0;
        ctx->m.versioned.manager_ctx = ctx;
        ctx->m.versioned.deleter = _pa_dlpack_deleter_ver;
        ctx->m.versioned.flags = 0;
        if (!do_copy && self->readonly) ctx->m.versioned.flags |= PA_DLPACK_FLAG_READ_ONLY;
        if (do_copy) ctx->m.versioned.flags |= PA_DLPACK_FLAG_IS_COPIED;
        ctx->m.versioned.dl_tensor = t;
        cap = PyCapsule_New(&ctx->m.versioned, "dltensor_versioned", _pa_dlpack_cap_dtor_ver);
    } else {
        ctx->m.legacy.dl_tensor = t;
        ctx->m.legacy.manager_ctx = ctx;
        ctx->m.legacy.deleter = _pa_dlpack_deleter_legacy;
        cap = PyCapsule_New(&ctx->m.legacy, "dltensor", _pa_dlpack_cap_dtor_legacy);
    }
    if (!cap) {
        _pa_dlpack_ctx_free(ctx);
        return NULL;
    }
    return cap;
}

static PyObject *_pa_buf_to_numpy(PyObject *obj, PyObject *args, PyObject *kwargs) {
    static char *kwlist[] = {"shape", NULL};
    PyObject *shape = Py_None;
    if (!PyArg_ParseTupleAndKeywords(args, kwargs, "|O:to_numpy", kwlist, &shape)) return NULL;
    PyObject *np = PyImport_ImportModule("numpy");
    if (!np) return NULL;
    PyObject *arr = PyObject_CallMethod(np, "asarray", "O", obj);
    Py_DECREF(np);
    if (!arr) return NULL;
    if (shape != Py_None) {
        PyObject *reshaped = PyObject_CallMethod(arr, "reshape", "O", shape);
        Py_DECREF(arr);
        return reshaped;
    }
    return arr;
}

static PyGetSetDef _pa_buf_getset[] = {
    {"__array_interface__", _pa_buf_get_array_interface, NULL, "NumPy __array_interface__ v3 zero-copy descriptor", NULL},
    {"dtype",    _pa_buf_get_dtype,    NULL, "Element scalar dtype name", NULL},
    {"shape",    _pa_buf_get_shape,    NULL, "1D buffer shape tuple", NULL},
    {"itemsize", _pa_buf_get_itemsize, NULL, "Element size in bytes", NULL},
    {"nbytes",   _pa_buf_get_nbytes,   NULL, "Total buffer size in bytes", NULL},
    {"ptr",      _pa_buf_get_ptr,      NULL, "Raw C data pointer address", NULL},
    {"readonly", _pa_buf_get_readonly, NULL, "Whether buffer is read-only", NULL},
    {"exports",  _pa_buf_get_exports,  NULL, "Active zero-copy buffer/DLPack export count", NULL},
    {NULL, NULL, NULL, NULL, NULL}
};

static PyMethodDef _pa_buf_methods[] = {
    {"__dlpack__",        (PyCFunction)(void (*)(void))_pa_buf_dlpack,   METH_VARARGS | METH_KEYWORDS, "Export zero-copy DLPack capsule"},
    {"__dlpack_device__", _pa_buf_dlpack_device,                         METH_NOARGS,                  "Return DLPack device tuple (1, 0)"},
    {"to_numpy",          (PyCFunction)(void (*)(void))_pa_buf_to_numpy, METH_VARARGS | METH_KEYWORDS, "Return zero-copy numpy.ndarray view"},
    {NULL, NULL, 0, NULL}
};

static PyType_Slot _pa_buf_slots[] = {
    {Py_tp_dealloc,       (void *)_pa_buf_dealloc},
    {Py_tp_repr,          (void *)_pa_buf_repr},
    {Py_tp_methods,       (void *)_pa_buf_methods},
    {Py_tp_getset,        (void *)_pa_buf_getset},
    {Py_sq_length,        (void *)_pa_buf_sq_length},
    {Py_sq_item,          (void *)_pa_buf_sq_item},
    {Py_mp_subscript,     (void *)_pa_buf_mp_subscript},
    {Py_bf_getbuffer,     (void *)_pa_buf_getbuffer},
    {Py_bf_releasebuffer, (void *)_pa_buf_releasebuffer},
    {0, NULL}
};

static PyObject *_pa_create_buffer_type(const char *qualname) {
    PyType_Spec spec = {
        qualname,
        (int)sizeof(PaBufferObject),
        0,
        Py_TPFLAGS_DEFAULT,
        _pa_buf_slots
    };
    return PyType_FromSpec(&spec);
}

static PyObject *_pa_buffer_new_owned(PyObject *buf_type, void *ptr, int64_t len, int64_t cap, int32_t elem) {
    PaBufferObject *self = (PaBufferObject *)PyType_GenericAlloc((PyTypeObject *)buf_type, 0);
    if (!self) {
        if (ptr) free(ptr);
        return NULL;
    }
    self->data = ptr;
    self->len = len;
    self->cap = cap;
    self->elem = elem;
    self->readonly = 0;
    self->owns_memory = 1;
    self->exports = 0;
    return (PyObject *)self;
}

static PyObject *_pa_buffer_new_borrowed(PyObject *buf_type, void *ptr, int64_t len, int32_t elem, int32_t readonly) {
    PaBufferObject *self = (PaBufferObject *)PyType_GenericAlloc((PyTypeObject *)buf_type, 0);
    if (!self) return NULL;
    self->data = ptr;
    self->len = len;
    self->cap = len;
    self->elem = elem;
    self->readonly = readonly ? 1 : 0;
    self->owns_memory = 0;
    self->exports = 0;
    return (PyObject *)self;
}

static void _pa_buffer_invalidate(PyObject *obj) {
    if (!obj) return;
    PaBufferObject *self = (PaBufferObject *)obj;
    if (!self->owns_memory && self->exports == 0) {
        self->data = NULL;
        self->len = 0;
    }
}

/* ---- PaCSR: zero-copy owner for flattened Vec[Vec[T]] (CSR data + offsets) ---- */
typedef struct {
    PyObject_HEAD
    PyObject *data_buf;     /* PaBufferObject of T */
    PyObject *offsets_buf;  /* PaBufferObject of i64 */
} PaCSRObject;

static void _pa_csr_dealloc(PyObject *obj) {
    PaCSRObject *self = (PaCSRObject *)obj;
    Py_XDECREF(self->data_buf);
    Py_XDECREF(self->offsets_buf);
    PyTypeObject *tp = Py_TYPE(obj);
    freefunc free_fn = (freefunc)PyType_GetSlot(tp, Py_tp_free);
    free_fn(obj);
    Py_DECREF(tp);
}

static int64_t _pa_csr_nrows(const PaCSRObject *self) {
    PaBufferObject *ob = (PaBufferObject *)self->offsets_buf;
    if (!ob || ob->len <= 1) return 0;
    return ob->len - 1;
}

static PyObject *_pa_csr_repr(PyObject *obj) {
    PaCSRObject *self = (PaCSRObject *)obj;
    PaBufferObject *db = (PaBufferObject *)self->data_buf;
    return PyUnicode_FromFormat(
        "<PaCSR rows=%lld nnz=%lld dtype=%s>",
        (long long)_pa_csr_nrows(self),
        (long long)(db ? db->len : 0),
        db ? PA_ELEM_DTYPE[db->elem] : "?"
    );
}

static Py_ssize_t _pa_csr_sq_length(PyObject *obj) {
    return (Py_ssize_t)_pa_csr_nrows((const PaCSRObject *)obj);
}

static PyObject *_pa_csr_get_row(PyObject *obj, Py_ssize_t idx) {
    PaCSRObject *self = (PaCSRObject *)obj;
    int64_t nrows = _pa_csr_nrows(self);
    if (idx < 0) idx += (Py_ssize_t)nrows;
    if (idx < 0 || idx >= (Py_ssize_t)nrows) {
        PyErr_SetString(PyExc_IndexError, "PaCSR row index out of range");
        return NULL;
    }
    PaBufferObject *ob = (PaBufferObject *)self->offsets_buf;
    const int64_t *offs = (const int64_t *)ob->data;
    int64_t s = offs[idx], e = offs[idx + 1];
    PyObject *mv = PyMemoryView_FromObject(self->data_buf);
    if (!mv) return NULL;
    PyObject *so = PyLong_FromLongLong((long long)s);
    PyObject *eo = PyLong_FromLongLong((long long)e);
    if (!so || !eo) { Py_XDECREF(so); Py_XDECREF(eo); Py_DECREF(mv); return NULL; }
    PyObject *sl = PySlice_New(so, eo, NULL);
    Py_DECREF(so); Py_DECREF(eo);
    if (!sl) { Py_DECREF(mv); return NULL; }
    PyObject *row_view = PyObject_GetItem(mv, sl);
    Py_DECREF(sl);
    Py_DECREF(mv);
    return row_view;
}

static PyObject *_pa_csr_mp_subscript(PyObject *obj, PyObject *key) {
    if (PyIndex_Check(key)) {
        Py_ssize_t idx = PyNumber_AsSsize_t(key, PyExc_IndexError);
        if (idx == -1 && PyErr_Occurred()) return NULL;
        return _pa_csr_get_row(obj, idx);
    }
    PyObject *tname = _pa_type_name_obj(key);
    if (tname) {
        PyErr_Format(PyExc_TypeError, "PaCSR row index must be an integer, not %U", tname);
        Py_DECREF(tname);
    }
    return NULL;
}

static PyObject *_pa_csr_get_data(PyObject *obj, void *c) {
    (void)c;
    PyObject *r = ((PaCSRObject *)obj)->data_buf;
    Py_INCREF(r);
    return r;
}
static PyObject *_pa_csr_get_offsets(PyObject *obj, void *c) {
    (void)c;
    PyObject *r = ((PaCSRObject *)obj)->offsets_buf;
    Py_INCREF(r);
    return r;
}

static PyObject *_pa_csr_to_numpy(PyObject *obj, PyObject *args) {
    (void)args;
    PaCSRObject *self = (PaCSRObject *)obj;
    PyObject *np = PyImport_ImportModule("numpy");
    if (!np) return NULL;
    PyObject *d = PyObject_CallMethod(np, "asarray", "O", self->data_buf);
    PyObject *o = d ? PyObject_CallMethod(np, "asarray", "O", self->offsets_buf) : NULL;
    Py_DECREF(np);
    if (!d || !o) { Py_XDECREF(d); Py_XDECREF(o); return NULL; }
    PyObject *tup = PyTuple_New(2);
    if (!tup) { Py_DECREF(d); Py_DECREF(o); return NULL; }
    PyTuple_SetItem(tup, 0, d);
    PyTuple_SetItem(tup, 1, o);
    return tup;
}

static PyGetSetDef _pa_csr_getset[] = {
    {"data",    _pa_csr_get_data,    NULL, "Flat contiguous CSR values (PaBuffer)", NULL},
    {"offsets", _pa_csr_get_offsets, NULL, "CSR row offsets (PaBuffer[int64])", NULL},
    {"indptr",  _pa_csr_get_offsets, NULL, "CSR row indptr alias (PaBuffer[int64])", NULL},
    {NULL, NULL, NULL, NULL, NULL}
};

static PyMethodDef _pa_csr_methods[] = {
    {"to_numpy", _pa_csr_to_numpy, METH_NOARGS, "Return zero-copy (data_ndarray, offsets_ndarray) tuple"},
    {NULL, NULL, 0, NULL}
};

static PyType_Slot _pa_csr_slots[] = {
    {Py_tp_dealloc,   (void *)_pa_csr_dealloc},
    {Py_tp_repr,      (void *)_pa_csr_repr},
    {Py_tp_methods,   (void *)_pa_csr_methods},
    {Py_tp_getset,    (void *)_pa_csr_getset},
    {Py_sq_length,    (void *)_pa_csr_sq_length},
    {Py_sq_item,      (void *)_pa_csr_get_row},
    {Py_mp_subscript, (void *)_pa_csr_mp_subscript},
    {0, NULL}
};

static PyObject *_pa_create_csr_type(const char *qualname) {
    PyType_Spec spec = {
        qualname,
        (int)sizeof(PaCSRObject),
        0,
        Py_TPFLAGS_DEFAULT,
        _pa_csr_slots
    };
    return PyType_FromSpec(&spec);
}

static PyObject *_pa_csr_new_owned(
    PyObject *csr_type, PyObject *buf_type,
    void *data_ptr, int64_t data_len, int64_t data_cap, int32_t data_elem,
    void *offs_ptr, int64_t offs_len, int64_t offs_cap
) {
    PyObject *db = _pa_buffer_new_owned(buf_type, data_ptr, data_len, data_cap, data_elem);
    if (!db) {
        if (offs_ptr) free(offs_ptr);
        return NULL;
    }
    PyObject *ob = _pa_buffer_new_owned(buf_type, offs_ptr, offs_len, offs_cap, PA_ELEM_I64);
    if (!ob) {
        Py_DECREF(db);
        return NULL;
    }
    PaCSRObject *self = (PaCSRObject *)PyType_GenericAlloc((PyTypeObject *)csr_type, 0);
    if (!self) {
        Py_DECREF(db);
        Py_DECREF(ob);
        return NULL;
    }
    self->data_buf = db;
    self->offsets_buf = ob;
    return (PyObject *)self;
}

/* ---- Unified 3-protocol zero-copy input acquirer (Buffer Protocol -> DLPack -> __array_interface__) ---- */
typedef enum {
    PA_LEASE_NONE = 0,
    PA_LEASE_PYBUF = 1,
    PA_LEASE_DLPACK_VER = 2,
    PA_LEASE_DLPACK_OLD = 3,
    PA_LEASE_ARRAY_IFACE = 4
} PaLeaseKind;

typedef struct {
    PaLeaseKind kind;
    void *buf;
    int64_t len;
    size_t nbytes;
    Py_buffer pybuf;
    PaDLManagedTensorVersioned *dl_ver;
    PaDLManagedTensor *dl_old;
    PyObject *keepalive;
} PaSpanLease;

static void _pa_release_span(PaSpanLease *lease) {
    if (!lease) return;
    switch (lease->kind) {
    case PA_LEASE_PYBUF:
        PyBuffer_Release(&lease->pybuf);
        break;
    case PA_LEASE_DLPACK_VER:
        if (lease->dl_ver && lease->dl_ver->deleter) lease->dl_ver->deleter(lease->dl_ver);
        lease->dl_ver = NULL;
        break;
    case PA_LEASE_DLPACK_OLD:
        if (lease->dl_old && lease->dl_old->deleter) lease->dl_old->deleter(lease->dl_old);
        lease->dl_old = NULL;
        break;
    case PA_LEASE_ARRAY_IFACE:
        Py_XDECREF(lease->keepalive);
        lease->keepalive = NULL;
        break;
    default:
        break;
    }
    lease->kind = PA_LEASE_NONE;
    lease->buf = NULL;
    lease->len = 0;
    lease->nbytes = 0;
}

static int _pa_elem_kind(int32_t elem) {
    /* 0: signed int, 1: unsigned int, 2: float, 3: bool */
    if (elem == PA_ELEM_I32 || elem == PA_ELEM_I64) return 0;
    if (elem == PA_ELEM_U8 || elem == PA_ELEM_U32 || elem == PA_ELEM_U64) return 1;
    if (elem == PA_ELEM_F32 || elem == PA_ELEM_F64) return 2;
    return 3;
}

static int _pa_check_pybuf_fmt(const Py_buffer *v, int32_t elem) {
    Py_ssize_t esize = PA_ELEM_SIZE[elem];
    int kind = _pa_elem_kind(elem);
    const char *tname = PA_ELEM_NAME[elem];
    if (v->itemsize != esize || (esize > 0 && (v->len % esize) != 0)) {
        PyErr_Format(PyExc_ValueError,
                     "buffer itemsize %zd (len %zd) does not match span[%s] (size %zd)",
                     v->itemsize, v->len, tname, esize);
        return 0;
    }
    const char *f = (v->format && v->format[0]) ? v->format : "B";
    int is_le = _pa_is_little_endian();
    if (*f == '@' || *f == '=') {
        f++;
    } else if (*f == '<') {
        if (!is_le) { PyErr_Format(PyExc_ValueError, "non-native endianness '%s' for span[%s]", v->format, tname); return 0; }
        f++;
    } else if (*f == '>') {
        if (is_le) { PyErr_Format(PyExc_ValueError, "non-native endianness '%s' for span[%s]", v->format, tname); return 0; }
        f++;
    } else if (*f == '!') {
        PyErr_Format(PyExc_ValueError, "non-native endianness '%s' for span[%s]", v->format, tname);
        return 0;
    }
    char c = f[0];
    int ok = (f[1] == 0) && (
        (kind == 0 && (c == 'b' || c == 'h' || c == 'i' || c == 'l' || c == 'q' || c == 'n')) ||
        (kind == 1 && (c == 'B' || c == 'H' || c == 'I' || c == 'L' || c == 'Q' || c == 'N')) ||
        (kind == 2 && (c == 'f' || c == 'd')) ||
        (kind == 3 && (c == '?' || c == 'B'))
    );
    if (!ok) {
        PyErr_Format(PyExc_ValueError, "buffer format '%s' does not match span[%s]", v->format ? v->format : "B", tname);
        return 0;
    }
    return 1;
}

static int _pa_validate_dltensor(const PaDLTensor *t, int32_t elem, int64_t *out_numel, void **out_ptr, size_t *out_nbytes) {
    const char *tname = PA_ELEM_NAME[elem];
    if (t->device.device_type != PA_DL_CPU) {
        PyErr_Format(PyExc_ValueError, "DLPack tensor must be on CPU (device_type=1), got %d", (int)t->device.device_type);
        return 0;
    }
    if (t->dtype.lanes != 1 || t->dtype.code != PA_ELEM_DL_CODE[elem] || t->dtype.bits != PA_ELEM_DL_BITS[elem]) {
        PyErr_Format(PyExc_ValueError,
                     "DLPack dtype (code=%u, bits=%u, lanes=%u) does not match span[%s]",
                     (unsigned)t->dtype.code, (unsigned)t->dtype.bits, (unsigned)t->dtype.lanes, tname);
        return 0;
    }
    if (t->ndim < 0) {
        PyErr_SetString(PyExc_ValueError, "DLPack tensor has negative ndim");
        return 0;
    }
    int64_t numel = 1;
    for (int32_t d = 0; d < t->ndim; d++) {
        int64_t dim = t->shape[d];
        if (dim < 0) {
            PyErr_SetString(PyExc_ValueError, "DLPack tensor has negative dimension");
            return 0;
        }
        if (dim == 0) {
            numel = 0;
        } else if (numel > 0 && (uint64_t)numel > (uint64_t)INT64_MAX / (uint64_t)dim) {
            PyErr_SetString(PyExc_OverflowError, "DLPack tensor element count overflow");
            return 0;
        } else {
            numel *= dim;
        }
    }
    /* Verify C-contiguity when strides are explicitly provided */
    if (t->strides && numel > 1) {
        int64_t expected = 1;
        for (int32_t d = t->ndim - 1; d >= 0; d--) {
            int64_t dim = t->shape[d];
            if (dim > 1) {
                if (t->strides[d] != expected) {
                    PyErr_SetString(PyExc_ValueError, "DLPack input tensor must be C-contiguous");
                    return 0;
                }
                expected *= dim;
            }
        }
    }
    size_t esize = (size_t)PA_ELEM_SIZE[elem];
    if ((uint64_t)numel > (uint64_t)SIZE_MAX / (uint64_t)esize) {
        PyErr_SetString(PyExc_OverflowError, "DLPack tensor byte size overflow");
        return 0;
    }
    size_t nbytes = (size_t)numel * esize;
    if (numel > 0 && !t->data) {
        PyErr_SetString(PyExc_ValueError, "DLPack tensor has NULL data pointer");
        return 0;
    }
    void *ptr = (numel > 0) ? (void *)((uint8_t *)t->data + t->byte_offset) : (void *)&_pa_empty_dummy;
    *out_numel = numel;
    *out_ptr = ptr;
    *out_nbytes = nbytes;
    return 1;
}

static int _pa_acquire_span_dlpack(PyObject *o, int32_t elem, int writable, PaSpanLease *lease) {
    /* Fast device pre-check if __dlpack_device__ is available */
    if (PyObject_HasAttrString(o, "__dlpack_device__")) {
        PyObject *dev = PyObject_CallMethod(o, "__dlpack_device__", NULL);
        if (!dev) return 0;
        if (!PySequence_Check(dev) || PySequence_Size(dev) != 2) {
            Py_DECREF(dev);
            PyErr_SetString(PyExc_ValueError, "__dlpack_device__() did not return a 2-tuple");
            return 0;
        }
        PyObject *d0 = PySequence_GetItem(dev, 0);
        long dtype = d0 ? PyLong_AsLong(d0) : -1;
        Py_XDECREF(d0);
        Py_DECREF(dev);
        if (PyErr_Occurred()) return 0;
        if (dtype != PA_DL_CPU) {
            PyErr_Format(PyExc_ValueError, "DLPack input must reside on CPU (device_type=1), got %ld", dtype);
            return 0;
        }
    }

    PyObject *dlfn = PyObject_GetAttrString(o, "__dlpack__");
    if (!dlfn) return 0;

    /* Try DLPack v1.0 first: __dlpack__(max_version=(1, 0)) */
    PyObject *empty_args = PyTuple_New(0);
    PyObject *kwargs = PyDict_New();
    PyObject *ver = PyTuple_New(2);
    if (!empty_args || !kwargs || !ver) {
        Py_XDECREF(empty_args); Py_XDECREF(kwargs); Py_XDECREF(ver); Py_DECREF(dlfn);
        return 0;
    }
    PyTuple_SetItem(ver, 0, PyLong_FromLong(1));
    PyTuple_SetItem(ver, 1, PyLong_FromLong(0));
    PyDict_SetItemString(kwargs, "max_version", ver);
    Py_DECREF(ver);

    PyObject *cap = PyObject_Call(dlfn, empty_args, kwargs);
    Py_DECREF(kwargs);
    if (!cap && PyErr_ExceptionMatches(PyExc_TypeError)) {
        PyErr_Clear();
        cap = PyObject_Call(dlfn, empty_args, NULL);
    }
    Py_DECREF(empty_args);
    Py_DECREF(dlfn);
    if (!cap) return 0;

    if (PyCapsule_IsValid(cap, "dltensor_versioned")) {
        PaDLManagedTensorVersioned *mv = (PaDLManagedTensorVersioned *)PyCapsule_GetPointer(cap, "dltensor_versioned");
        if (!mv) { Py_DECREF(cap); return 0; }
        if (mv->version.major != 1) {
            Py_DECREF(cap);
            PyErr_Format(PyExc_ValueError, "Unsupported DLPack major version %u", (unsigned)mv->version.major);
            return 0;
        }
        if (writable && (mv->flags & PA_DLPACK_FLAG_READ_ONLY)) {
            Py_DECREF(cap);
            PyErr_SetString(PyExc_BufferError, "DLPack tensor is read-only; cannot pass to mutated span parameter");
            return 0;
        }
        int64_t numel = 0; void *ptr = NULL; size_t nbytes = 0;
        if (!_pa_validate_dltensor(&mv->dl_tensor, elem, &numel, &ptr, &nbytes)) {
            Py_DECREF(cap);
            return 0;
        }
        if (PyCapsule_SetName(cap, "used_dltensor_versioned") != 0) {
            Py_DECREF(cap);
            return 0;
        }
        Py_DECREF(cap);
        lease->kind = PA_LEASE_DLPACK_VER;
        lease->buf = ptr;
        lease->len = numel;
        lease->nbytes = nbytes;
        lease->dl_ver = mv;
        return 1;
    }

    if (PyCapsule_IsValid(cap, "dltensor")) {
        PaDLManagedTensor *m = (PaDLManagedTensor *)PyCapsule_GetPointer(cap, "dltensor");
        if (!m) { Py_DECREF(cap); return 0; }
        int64_t numel = 0; void *ptr = NULL; size_t nbytes = 0;
        if (!_pa_validate_dltensor(&m->dl_tensor, elem, &numel, &ptr, &nbytes)) {
            Py_DECREF(cap);
            return 0;
        }
        if (PyCapsule_SetName(cap, "used_dltensor") != 0) {
            Py_DECREF(cap);
            return 0;
        }
        Py_DECREF(cap);
        lease->kind = PA_LEASE_DLPACK_OLD;
        lease->buf = ptr;
        lease->len = numel;
        lease->nbytes = nbytes;
        lease->dl_old = m;
        return 1;
    }

    Py_DECREF(cap);
    PyErr_SetString(PyExc_ValueError, "__dlpack__() did not return a valid 'dltensor' or 'dltensor_versioned' capsule");
    return 0;
}

static int _pa_acquire_span_ai(PyObject *o, int32_t elem, int writable, PaSpanLease *lease) {
    PyObject *ai = PyObject_GetAttrString(o, "__array_interface__");
    if (!ai) return 0;
    if (!PyDict_Check(ai)) {
        Py_DECREF(ai);
        PyErr_SetString(PyExc_ValueError, "__array_interface__ must be a dict");
        return 0;
    }

    PyObject *ver = PyDict_GetItemString(ai, "version");
    if (ver) {
        long v = PyLong_AsLong(ver);
        if (PyErr_Occurred() || v != 3) {
            Py_DECREF(ai);
            if (!PyErr_Occurred()) PyErr_Format(PyExc_ValueError, "unsupported __array_interface__ version %ld (expected 3)", v);
            return 0;
        }
    }

    /* Validate typestr */
    PyObject *ts_obj = PyDict_GetItemString(ai, "typestr");
    if (!ts_obj || !PyUnicode_Check(ts_obj)) {
        Py_DECREF(ai);
        PyErr_SetString(PyExc_ValueError, "__array_interface__ missing valid 'typestr'");
        return 0;
    }
    Py_ssize_t ts_len = 0;
    const char *ts = PyUnicode_AsUTF8AndSize(ts_obj, &ts_len);
    if (!ts || ts_len < 3) {
        Py_DECREF(ai);
        if (!PyErr_Occurred()) PyErr_SetString(PyExc_ValueError, "invalid __array_interface__ typestr");
        return 0;
    }
    int is_le = _pa_is_little_endian();
    char e0 = ts[0], k0 = ts[1];
    long width = strtol(ts + 2, NULL, 10);
    int endian_ok = (e0 == '|') || (e0 == '=') || (e0 == '<' && is_le) || (e0 == '>' && !is_le);
    if (!endian_ok) {
        Py_DECREF(ai);
        PyErr_Format(PyExc_ValueError, "non-native endianness in __array_interface__ typestr '%s' for span[%s]", ts, PA_ELEM_NAME[elem]);
        return 0;
    }
    int ekind = _pa_elem_kind(elem);
    int kind_ok = (ekind == 0 && k0 == 'i') || (ekind == 1 && k0 == 'u')
               || (ekind == 2 && k0 == 'f') || (ekind == 3 && k0 == 'b');
    if (!kind_ok || width != (long)PA_ELEM_SIZE[elem]) {
        Py_DECREF(ai);
        PyErr_Format(PyExc_ValueError, "__array_interface__ typestr '%s' does not match span[%s]", ts, PA_ELEM_NAME[elem]);
        return 0;
    }

    /* Validate shape & compute numel */
    PyObject *shape = PyDict_GetItemString(ai, "shape");
    if (!shape || !PySequence_Check(shape)) {
        Py_DECREF(ai);
        PyErr_SetString(PyExc_ValueError, "__array_interface__ missing valid 'shape'");
        return 0;
    }
    Py_ssize_t ndim = PySequence_Size(shape);
    if (ndim < 0) { Py_DECREF(ai); return 0; }

    int64_t *dims = ndim > 0 ? (int64_t *)malloc((size_t)ndim * sizeof(int64_t)) : NULL;
    if (ndim > 0 && !dims) { Py_DECREF(ai); PyErr_NoMemory(); return 0; }
    int64_t numel = 1;
    for (Py_ssize_t d = 0; d < ndim; d++) {
        PyObject *di = PySequence_GetItem(shape, d);
        long long dv = di ? PyLong_AsLongLong(di) : -1;
        Py_XDECREF(di);
        if (PyErr_Occurred() || dv < 0) {
            free(dims); Py_DECREF(ai);
            if (!PyErr_Occurred()) PyErr_SetString(PyExc_ValueError, "__array_interface__ has negative dimension");
            return 0;
        }
        dims[d] = (int64_t)dv;
        if (dv == 0) {
            numel = 0;
        } else if (numel > 0 && (uint64_t)numel > (uint64_t)INT64_MAX / (uint64_t)dv) {
            free(dims); Py_DECREF(ai);
            PyErr_SetString(PyExc_OverflowError, "__array_interface__ element count overflow");
            return 0;
        } else {
            numel *= (int64_t)dv;
        }
    }

    /* Validate strides (in bytes) if present and not None */
    PyObject *strides = PyDict_GetItemString(ai, "strides");
    if (strides && strides != Py_None) {
        if (!PySequence_Check(strides) || PySequence_Size(strides) != ndim) {
            free(dims); Py_DECREF(ai);
            PyErr_SetString(PyExc_ValueError, "__array_interface__ strides length mismatch");
            return 0;
        }
        if (numel > 1) {
            int64_t expected_bytes = (int64_t)PA_ELEM_SIZE[elem];
            for (Py_ssize_t d = ndim - 1; d >= 0; d--) {
                PyObject *si = PySequence_GetItem(strides, d);
                long long sv = si ? PyLong_AsLongLong(si) : -1;
                Py_XDECREF(si);
                if (PyErr_Occurred()) { free(dims); Py_DECREF(ai); return 0; }
                if (dims[d] > 1) {
                    if (sv != expected_bytes) {
                        free(dims); Py_DECREF(ai);
                        PyErr_SetString(PyExc_ValueError, "__array_interface__ buffer must be C-contiguous");
                        return 0;
                    }
                    expected_bytes *= dims[d];
                }
            }
        }
    }
    free(dims);

    /* Validate data = (ptr, readonly) */
    PyObject *data = PyDict_GetItemString(ai, "data");
    if (!data || !PyTuple_Check(data) || PyTuple_Size(data) != 2) {
        Py_DECREF(ai);
        PyErr_SetString(PyExc_ValueError, "__array_interface__['data'] must be a (ptr, readonly) 2-tuple");
        return 0;
    }
    PyObject *p_obj = PyTuple_GetItem(data, 0);
    PyObject *ro_obj = PyTuple_GetItem(data, 1);
    int ro = PyObject_IsTrue(ro_obj);
    if (ro < 0) { Py_DECREF(ai); return 0; }
    if (writable && ro) {
        Py_DECREF(ai);
        PyErr_SetString(PyExc_BufferError, "__array_interface__ buffer is read-only; cannot pass to mutated span parameter");
        return 0;
    }
    void *ptr = PyLong_AsVoidPtr(p_obj);
    if (PyErr_Occurred()) { Py_DECREF(ai); return 0; }

    size_t esize = (size_t)PA_ELEM_SIZE[elem];
    if ((uint64_t)numel > (uint64_t)SIZE_MAX / (uint64_t)esize) {
        Py_DECREF(ai);
        PyErr_SetString(PyExc_OverflowError, "__array_interface__ byte size overflow");
        return 0;
    }
    size_t nbytes = (size_t)numel * esize;
    if (numel > 0 && !ptr) {
        Py_DECREF(ai);
        PyErr_SetString(PyExc_ValueError, "__array_interface__ has NULL data pointer");
        return 0;
    }

    lease->kind = PA_LEASE_ARRAY_IFACE;
    lease->buf = (numel > 0) ? ptr : (void *)&_pa_empty_dummy;
    lease->len = numel;
    lease->nbytes = nbytes;
    lease->keepalive = ai;  /* keep dict + backing data alive until release */
    return 1;
}

static int _pa_acquire_span(PyObject *o, int32_t elem, int writable, PaSpanLease *lease) {
    memset(lease, 0, sizeof(*lease));
    /* 1. Fast path: CPython Buffer Protocol (ndarray, PaBuffer, memoryview, array.array, bytes, bytearray) */
    if (PyObject_CheckBuffer(o)) {
        int bflags = PyBUF_C_CONTIGUOUS | PyBUF_FORMAT | (writable ? PyBUF_WRITABLE : 0);
        if (PyObject_GetBuffer(o, &lease->pybuf, bflags) != 0) {
            return 0; /* Preserve BufferError/TypeError (e.g. non-contiguous or read-only for mut) */
        }
        if (!_pa_check_pybuf_fmt(&lease->pybuf, elem)) {
            PyBuffer_Release(&lease->pybuf);
            return 0;
        }
        lease->kind = PA_LEASE_PYBUF;
        lease->buf = (lease->pybuf.len > 0 && lease->pybuf.buf) ? lease->pybuf.buf : (void *)&_pa_empty_dummy;
        lease->len = (int64_t)(lease->pybuf.len / PA_ELEM_SIZE[elem]);
        lease->nbytes = (size_t)lease->pybuf.len;
        return 1;
    }
    /* 2. Fallback: DLPack protocol (__dlpack__ / __dlpack_device__) */
    if (PyObject_HasAttrString(o, "__dlpack__")) {
        return _pa_acquire_span_dlpack(o, elem, writable, lease);
    }
    /* 3. Fallback: NumPy __array_interface__ v3 */
    if (PyObject_HasAttrString(o, "__array_interface__")) {
        return _pa_acquire_span_ai(o, elem, writable, lease);
    }
    PyObject *tname = _pa_type_name_obj(o);
    if (tname) {
        PyErr_Format(
            PyExc_TypeError,
            "expected a contiguous buffer, DLPack tensor, or __array_interface__ object for span[%s], got %U",
            PA_ELEM_NAME[elem], tname
        );
        Py_DECREF(tname);
    }
    return 0;
}

#endif /* PA_RUNTIME_INTEROP_H */
