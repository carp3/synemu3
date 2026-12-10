/* SPDX-License-Identifier: GPL-2.0-or-later */
/* synemu3: Media Foundation H.264 backend for vdec (Windows 10/11). Uses the decoder that ships with Windows
 * (CLSID_CMSH264DecoderMFT, software, synchronous MFT). It takes Annex-B input as is and returns NV12 pictures in
 * display order, some access units later: each input sample's time carries vdec.c's tag, which comes back on the
 * picture. Windows "N" editions lack the decoder unless the Media Feature Pack is installed: open fails, and the
 * guest's libdce then reports that no decoder exists. */
#define COBJMACROS
#include <windows.h>
#include <mfapi.h>
#include <mfidl.h>
#include <mferror.h>
#include <mftransform.h>
#include <wmcodecdsp.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "vdec.h"

struct vdec_backend {
    IMFTransform *t;
    int w, h, ah, stride_hint;      /* display size, allocated (coded) height of the output buffers */
    DWORD out_size;                 /* bytes per output sample */
    int drained;
};

/* CODECAPI_AVLowLatencyMode (codecapi.h defines it for C++ only) */
/* CLSID_CMSH264DecoderMFT (declared in wmcodecdsp.h, but no import library defines it) */
static const GUID H264DecoderMFT = {0x62ce7e72, 0x4c71, 0x4d20, {0xb1, 0x5d, 0x45, 0x28, 0x31, 0xa8, 0x7d, 0x9d}};
static const GUID AVLowLatencyMode = {0x9c27891a, 0xed7a, 0x40e1, {0x88, 0xe8, 0xb2, 0x27, 0x27, 0xa0, 0x24, 0xee}};

const char *vdec_backend_name(void) { return "Media Foundation"; }

static int mf_ready;
static int mf_init(void)
{
    if (mf_ready) return mf_ready > 0;
    mf_ready = -1;
    if (FAILED(CoInitializeEx(NULL, COINIT_MULTITHREADED)) && FAILED(CoInitializeEx(NULL, COINIT_APARTMENTTHREADED))) {
        /* already initialised in another mode is fine */
    }
    if (FAILED(MFStartup(MF_VERSION, MFSTARTUP_NOSOCKET))) { fprintf(stderr, "[vdec/mf] MFStartup failed\n"); return 0; }
    mf_ready = 1;
    return 1;
}

/* choose NV12 output and read its geometry */
static int set_output(vdec_backend *b)
{
    IMFMediaType *mt = NULL; DWORD i; GUID sub; UINT64 fs; MFT_OUTPUT_STREAM_INFO si;
    for (i = 0; SUCCEEDED(IMFTransform_GetOutputAvailableType(b->t, 0, i, &mt)); i++) {
        if (SUCCEEDED(IMFMediaType_GetGUID(mt, &MF_MT_SUBTYPE, &sub)) && IsEqualGUID(&sub, &MFVideoFormat_NV12)) break;
        IMFMediaType_Release(mt); mt = NULL;
    }
    if (!mt) { fprintf(stderr, "[vdec/mf] no NV12 output\n"); return -1; }
    if (FAILED(IMFTransform_SetOutputType(b->t, 0, mt, 0))) { IMFMediaType_Release(mt); return -1; }
    if (SUCCEEDED(IMFMediaType_GetUINT64(mt, &MF_MT_FRAME_SIZE, &fs))) { b->w = (int)(fs >> 32); b->ah = b->h = (int)(UINT32)fs; }
    {   /* the picture can be smaller than the buffers (1080 lines in 1088) */
        MFVideoArea ap; UINT32 n = 0;
        if (SUCCEEDED(IMFMediaType_GetBlob(mt, &MF_MT_MINIMUM_DISPLAY_APERTURE, (UINT8 *)&ap, sizeof ap, &n)) && n == sizeof ap
            && ap.Area.cx > 0 && ap.Area.cy > 0) { b->w = ap.Area.cx; b->h = ap.Area.cy; }
    }
    { UINT32 st = 0; b->stride_hint = SUCCEEDED(IMFMediaType_GetUINT32(mt, &MF_MT_DEFAULT_STRIDE, &st)) ? (int)st : 0; }
    IMFMediaType_Release(mt);
    if (FAILED(IMFTransform_GetOutputStreamInfo(b->t, 0, &si))) return -1;
    b->out_size = si.cbSize;
    fprintf(stderr, "[vdec/mf] output %dx%d (buffers %d lines, %lu bytes)\n", b->w, b->h, b->ah, (unsigned long)b->out_size);
    return 0;
}

vdec_backend *vdec_backend_open(void)
{
    vdec_backend *b; IMFMediaType *in = NULL; HRESULT hr;
    if (!mf_init()) return NULL;
    b = calloc(1, sizeof *b);
    hr = CoCreateInstance(&H264DecoderMFT, NULL, CLSCTX_INPROC_SERVER, &IID_IMFTransform, (void **)&b->t);
    if (FAILED(hr)) { fprintf(stderr, "[vdec/mf] no H.264 decoder (0x%08lx; Windows N: install the Media Feature Pack)\n", (unsigned long)hr); free(b); return NULL; }
    {   /* fewer pictures held inside the decoder */
        ICodecAPI *api = NULL;
        if (SUCCEEDED(IMFTransform_QueryInterface(b->t, &IID_ICodecAPI, (void **)&api))) {
            VARIANT v; VariantInit(&v); v.vt = VT_UI4; v.ulVal = 1;
            ICodecAPI_SetValue(api, &AVLowLatencyMode, &v);
            ICodecAPI_Release(api);
        }
    }
    hr = MFCreateMediaType(&in);
    if (SUCCEEDED(hr)) hr = IMFMediaType_SetGUID(in, &MF_MT_MAJOR_TYPE, &MFMediaType_Video);
    if (SUCCEEDED(hr)) hr = IMFMediaType_SetGUID(in, &MF_MT_SUBTYPE, &MFVideoFormat_H264);
    if (SUCCEEDED(hr)) hr = IMFTransform_SetInputType(b->t, 0, in, 0);
    if (in) IMFMediaType_Release(in);
    if (FAILED(hr) || set_output(b)) { fprintf(stderr, "[vdec/mf] setup failed (0x%08lx)\n", (unsigned long)hr); vdec_backend_close(b); return NULL; }
    IMFTransform_ProcessMessage(b->t, MFT_MESSAGE_NOTIFY_BEGIN_STREAMING, 0);
    IMFTransform_ProcessMessage(b->t, MFT_MESSAGE_NOTIFY_START_OF_STREAM, 0);
    return b;
}

void vdec_backend_close(vdec_backend *b)
{
    if (!b) return;
    if (b->t) { IMFTransform_ProcessMessage(b->t, MFT_MESSAGE_NOTIFY_END_STREAMING, 0); IMFTransform_Release(b->t); }
    free(b);
}

/* hand one decoded sample to the callback */
static void deliver(vdec_backend *b, IMFSample *s, vdec_frame_cb cb, void *user)
{
    IMFMediaBuffer *mb = NULL; IMF2DBuffer *b2 = NULL; BYTE *p = NULL; LONG pitch = 0; LONGLONG t = 0;
    IMFSample_GetSampleTime(s, &t);
    if (FAILED(IMFSample_ConvertToContiguousBuffer(s, &mb))) return;
    if (SUCCEEDED(IMFMediaBuffer_QueryInterface(mb, &IID_IMF2DBuffer, (void **)&b2)) && SUCCEEDED(IMF2DBuffer_Lock2D(b2, &p, &pitch))) {
        if (pitch > 0) cb(user, (int64_t)t, p, (int)pitch, p + (size_t)pitch * b->ah, (int)pitch, b->w, b->h);
        IMF2DBuffer_Unlock2D(b2);
    } else {
        DWORD max = 0, cur = 0; int st = b->stride_hint > 0 ? b->stride_hint : b->w;
        if (SUCCEEDED(IMFMediaBuffer_Lock(mb, &p, &max, &cur))) {
            if (cur >= (DWORD)(st * b->ah * 3 / 2)) cb(user, (int64_t)t, p, st, p + (size_t)st * b->ah, st, b->w, b->h);
            IMFMediaBuffer_Unlock(mb);
        }
    }
    if (b2) IMF2DBuffer_Release(b2);
    IMFMediaBuffer_Release(mb);
}

/* collect every picture the decoder has ready */
static int pull(vdec_backend *b, vdec_frame_cb cb, void *user)
{
    for (;;) {
        MFT_OUTPUT_DATA_BUFFER od; DWORD status = 0; IMFSample *s = NULL; IMFMediaBuffer *mb = NULL; HRESULT hr;
        if (FAILED(MFCreateSample(&s)) || FAILED(MFCreateMemoryBuffer(b->out_size, &mb))) { if (s) IMFSample_Release(s); return -1; }
        IMFSample_AddBuffer(s, mb); IMFMediaBuffer_Release(mb);
        memset(&od, 0, sizeof od); od.pSample = s;
        hr = IMFTransform_ProcessOutput(b->t, 0, 1, &od, &status);
        if (od.pEvents) IMFCollection_Release(od.pEvents);
        if (hr == MF_E_TRANSFORM_STREAM_CHANGE) { IMFSample_Release(s); if (set_output(b)) return -1; continue; }
        if (hr == MF_E_TRANSFORM_NEED_MORE_INPUT) { IMFSample_Release(s); return 0; }
        if (FAILED(hr)) { IMFSample_Release(s); fprintf(stderr, "[vdec/mf] ProcessOutput 0x%08lx\n", (unsigned long)hr); return -1; }
        deliver(b, s, cb, user);
        IMFSample_Release(s);
    }
}

int vdec_backend_decode(vdec_backend *b, const uint8_t *au, size_t n, int64_t tag, vdec_frame_cb cb, void *user)
{
    IMFSample *s = NULL; IMFMediaBuffer *mb = NULL; BYTE *p; HRESULT hr; int tries;
    if (!n) {                                             /* end of stream: everything still inside */
        if (b->drained) return 0;
        b->drained = 1;
        IMFTransform_ProcessMessage(b->t, MFT_MESSAGE_COMMAND_DRAIN, 0);
        return pull(b, cb, user);
    }
    b->drained = 0;
    if (FAILED(MFCreateMemoryBuffer((DWORD)n, &mb))) return -1;
    if (FAILED(IMFMediaBuffer_Lock(mb, &p, NULL, NULL))) { IMFMediaBuffer_Release(mb); return -1; }
    memcpy(p, au, n);
    IMFMediaBuffer_Unlock(mb);
    IMFMediaBuffer_SetCurrentLength(mb, (DWORD)n);
    if (FAILED(MFCreateSample(&s))) { IMFMediaBuffer_Release(mb); return -1; }
    IMFSample_AddBuffer(s, mb); IMFMediaBuffer_Release(mb);
    IMFSample_SetSampleTime(s, (LONGLONG)tag);           /* comes back on the picture made from this input */
    IMFSample_SetSampleDuration(s, 1);
    for (tries = 0; tries < 2; tries++) {
        hr = IMFTransform_ProcessInput(b->t, 0, s, 0);
        if (hr != MF_E_NOTACCEPTING) break;
        if (pull(b, cb, user) < 0) break;                 /* full: take pictures out, then retry */
    }
    IMFSample_Release(s);
    if (FAILED(hr)) { fprintf(stderr, "[vdec/mf] ProcessInput 0x%08lx\n", (unsigned long)hr); return -1; }
    return pull(b, cb, user);
}
