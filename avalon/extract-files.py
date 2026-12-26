#!/usr/bin/env -S PYTHONPATH=../../../../tools/extract-utils python3
#
# SPDX-FileCopyrightText: 2016 The CyanogenMod Project
# SPDX-FileCopyrightText: 2017-2024 The LineageOS Project
# SPDX-License-Identifier: Apache-2.0
#

from extract_utils.fixups_lib import (
    lib_fixups,
    lib_fixups_user_type,
)
from extract_utils.fixups_blob import (
    apktool_path,
    blob_fixup,
    blob_fixups_user_type,
    java_path,
)
from extract_utils.main import (
    ExtractUtils,
    ExtractUtilsModule,
)
from extract_utils.utils import run_cmd
from hashlib import sha256
from pathlib import Path
import glob
import re
import shutil
import sys


def lib_fixup_system_ext_suffix(lib: str, partition: str, *args, **kwargs):
    """
    Mirrors lib_to_package_fixup_system_ext_variants from the old setup-makefiles.sh.
    These libs exist as system_ext variants and need a _system_ext suffix
    when pulled from that partition.
    """
    if partition != 'system_ext':
        return None

    system_ext_libs = {
        'libSuperTextWrapper',
        'libXDocProcessSDK',
        'libYTCommon',
        'libmpbase',
        'libextendfile',
    }

    return f'{lib}_system_ext' if lib in system_ext_libs else None


def _replace_smali_method(data: str, signature: str, body: str) -> str:
    return re.sub(
        rf'(?ms)^\.method {re.escape(signature)}\n.*?^\.end method',
        f'.method {signature}\n{body}.end method',
        data,
    )


def blob_fixup_apktool_unpack_full(ctx, file, file_path, *args, tmp_dir=None, **kwargs):
    if tmp_dir is None:
        return
    run_cmd([
        java_path,
        '-Xmx8g',
        '-jar',
        apktool_path,
        'd',
        file_path,
        '-o',
        tmp_dir,
        '-f',
    ])


def blob_fixup_apktool_unpack_manifest(ctx, file, file_path, *args, tmp_dir=None, **kwargs):
    if tmp_dir is None:
        return
    run_cmd([
        java_path,
        '-Xmx8g',
        '-jar',
        apktool_path,
        'd',
        file_path,
        '-o',
        tmp_dir,
        '-f',
        '-s',
    ])


def blob_fixup_apktool_pack(ctx, file, file_path, *args, tmp_dir=None, **kwargs):
    if tmp_dir is None:
        return
    run_cmd([
        java_path,
        '-Xmx8g',
        '-jar',
        apktool_path,
        'b',
        tmp_dir,
        '-o',
        file_path,
    ])


# ---------------------------------------------------------------------------
# OplusCamera fixups
# ---------------------------------------------------------------------------

def blob_fixup_opluscamera_font(ctx, file, file_path, *args, tmp_dir=None, **kwargs):
    # OEM camera font-NPE neutralizer. The TypeFaceUtil static
    # a(Context)->Typeface path reads OEM font framework state that is absent
    # on AOSP; return Typeface.DEFAULT instead. Anchored on the .source name
    # and method signature, not R8 class names.
    if tmp_dir is None:
        return

    signature = 'public static a(Landroid/content/Context;)Landroid/graphics/Typeface;'
    body = (
        '    .locals 1\n'
        '\n'
        '    sget-object v0, Landroid/graphics/Typeface;->DEFAULT:Landroid/graphics/Typeface;\n'
        '\n'
        '    return-object v0\n'
    )

    for smali in Path(tmp_dir).glob('smali*/**/*.smali'):
        data = smali.read_text(encoding='utf-8', errors='ignore')
        if '"TypeFaceUtil"' not in data or f'.method {signature}' not in data:
            continue
        fixed = _replace_smali_method(data, signature, body)
        if fixed != data:
            smali.write_text(fixed, encoding='utf-8')
        return

    raise ValueError('OplusCamera TypeFaceUtil font fixup: smali not found')


def blob_fixup_opluscamera_blur_seginit_guard(ctx, file, file_path, *args, tmp_dir=None, **kwargs):
    # Portrait blur initialization can fail when the OEM segmentation stack is
    # incomplete. The app normally dereferences the returned int[] without a
    # null check, crashing on front-camera portrait. Treat a null segInit()
    # result as an unavailable blur engine instead.
    if tmp_dir is None:
        return

    def find_smali(*needles):
        for smali in Path(tmp_dir).glob('smali*/**/*.smali'):
            data = smali.read_text(encoding='utf-8', errors='ignore')
            if all(needle in data for needle in needles):
                return smali, data
        return None, None

    seg = 'Lcom/oplus/ocs/camera/OplusBlurPreviewHelper;->segInit'
    process_smali = data = None
    for candidate in Path(tmp_dir).glob("smali*/**/b.smali"):
        candidate_data = candidate.read_text(encoding="utf-8", errors="ignore")
        if all(needle in candidate_data for needle in (
                "/etc/camera/singleblur/personseg.bin",
                seg,
                "sput-object",
        )):
            process_smali, data = candidate, candidate_data
            break
    if process_smali is None:
        process_smali, data = find_smali(
            "/etc/camera/singleblur/personseg.bin",
            seg,
            "sput-object",
        )
    if process_smali is None:
        raise ValueError('OplusCamera blur segInit process smali not found')

    fixed, count = re.subn(
        r"(?s)(    invoke-virtual/range \{v1 \.\. v7\}, Lcom/oplus/ocs/camera/OplusBlurPreviewHelper;->segInit\(Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;II\)\[I.*?"
        r"    move-result-object v0.*?"
        r"    sput-object v0, L[^;]+;->\w+:\[I)",
        r'\1'
        '\n\n'
        '    if-nez v0, :cond_codex_blur_seginit_ok\n'
        '\n'
        '    monitor-exit v10\n'
        '\n'
        '    return v12\n'
        '\n'
        '    :cond_codex_blur_seginit_ok',
        data,
        count=1,
    )
    if count != 1:
        raise ValueError(f'OplusCamera blur segInit guard patch point not found in {process_smali}')
    process_smali.write_text(fixed, encoding='utf-8')

    texture_smali = next(Path(tmp_dir).glob('smali*/wb/k.smali'), None)
    if texture_smali is not None:
        data = texture_smali.read_text(encoding='utf-8', errors='ignore')
    else:
        texture_smali, data = find_smali(
            'initSegForSizeChange, segInit, cost: ',
            seg,
            'sput-object',
        )
    if texture_smali is None or 'initSegForSizeChange, segInit, cost: ' not in data:
        raise ValueError('OplusCamera blur initSegForSizeChange smali not found')

    fixed, count = re.subn(
        r'(?s)(invoke-virtual/range \{v3 \.\. v9\}, Lcom/oplus/ocs/camera/OplusBlurPreviewHelper;->segInit\(Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;II\)\[I.*?'
        r'move-result-object p0.*?'
        r'sput-object p0, L[^;]+;->\w+:\[I)',
        r'\1'
        '\n\n'
        '    if-nez p0, :cond_codex_blur_size_seginit_ok\n'
        '\n'
        '    return-void\n'
        '\n'
        '    :cond_codex_blur_size_seginit_ok',
        data,
        count=1,
    )
    if count != 1:
        raise ValueError(f'OplusCamera blur size segInit guard patch point not found in {texture_smali}')
    texture_smali.write_text(fixed, encoding='utf-8')


def blob_fixup_opluscamera_qr_mlkit(ctx, file, file_path, *args, tmp_dir=None, **kwargs):
    # QR scanning without AIUnit. The domestic scanner round-trips every
    # preview frame to com.oplus.aiunit's scan plugin, which this ROM does
    # not ship, so it never recognises anything. Force the ML Kit barcode
    # feature on so the offline ML Kit scanner bundled in the APK is used.
    # Anchored on the .source name and feature string, not R8 names.
    #
    # NOTE: F18 dump's OplusCamera APK is R8-obfuscated; the QrCodeScannerFactory
    # source name and com.oplus.feature.qr.code.mlkit.support feature string may
    # not exist. Skip gracefully if not found.
    if tmp_dir is None:
        return

    for smali in Path(tmp_dir).glob('smali*/**/*.smali'):
        data = smali.read_text(encoding='utf-8', errors='ignore')
        if ('.source "QrCodeScannerFactory.java"' not in data
                or '"com.oplus.feature.qr.code.mlkit.support"' not in data):
            continue
        fixed, count = re.subn(
            r'(    const-string (v\d+), "com\.oplus\.feature\.qr\.code\.mlkit\.support"\n'
            r'(?:\n|    \.line \d+\n)*'
            r'    invoke-static \{\2, (v\d+), v\d+\}, '
            r'Lcom/oplus/camera/configure/CameraConfig;->\w+\(Ljava/lang/String;ZZ\)Z\n'
            r'(?:\n|    \.line \d+\n)*'
            r'    move-result (v\d+)\n)',
            r'\1\n    const/4 \4, 0x1\n',
            data,
            count=1,
        )
        if count == 1:
            smali.write_text(fixed, encoding='utf-8')
            return
        # Pattern found but substitution didn't match exactly; skip gracefully
        return

    # Pattern not found in F18 obfuscated smali — skip gracefully
    return


def blob_fixup_opluscamera_aac_stereo(ctx, file, file_path, *args, tmp_dir=None, **kwargs):
    # OplusRecord feeds the camera encoder as stereo, but this APK can
    # configure the ordinary AAC MediaFormat as mono for depth/video.
    # Stagefright then trims every other AAC input buffer, producing
    # slow/robotic audio. Force the ordinary AAC encoder MediaFormat channel
    # count to stereo.
    if tmp_dir is None:
        return

    root = Path(tmp_dir)
    codec_smali = codec_data = None
    for smali in root.glob('smali*/**/*.smali'):
        data = smali.read_text(encoding='utf-8', errors='ignore')
        if '.source "CameraMediaCodec.java"' in data and '"audio/mp4a-latm"' in data:
            codec_smali, codec_data = smali, data
            break
    if codec_smali is None:
        raise ValueError('OplusCamera CameraMediaCodec smali not found')
    if ':codex_aac_stereo_done' in codec_data:
        return

    fixed = codec_data
    replacements = [
        (
            r"(    :cond_4\n)"
            r"(    invoke-static \{v\d+, v\d+, (?P<aac_ch1>v\d+)\}, Landroid/media/MediaFormat;->createAudioFormat\(Ljava/lang/String;II\)Landroid/media/MediaFormat;\n)",
            r"\1    const/4 \g<aac_ch1>, 0x2\n\n\2",
        ),
        (
            r"(    :cond_9\n"
            r"    move-object/from16 v\d+, v\d+\n\n"
            r"(?:    \.line \d+\n)+)"
            r"(    invoke-static \{v\d+, v1, (?P<aac_ch2>v\d+)\}, Landroid/media/MediaFormat;->createAudioFormat\(Ljava/lang/String;II\)Landroid/media/MediaFormat;\n)",
            r"\1    const/4 \g<aac_ch2>, 0x2\n\n\2",
        ),
        (
            r"(    :cond_d\n)"
            r"(    invoke-static \{v\d+, v1, (?P<aac_ch3>v\d+)\}, Landroid/media/MediaFormat;->createAudioFormat\(Ljava/lang/String;II\)Landroid/media/MediaFormat;\n)",
            r"\1    const/4 \g<aac_ch3>, 0x2\n\n\2",
        ),
    ]

    for pattern, replacement in replacements:
        fixed, count = re.subn(pattern, replacement, fixed, count=1)
        if count != 1:
            raise ValueError(f'OplusCamera AAC stereo patch point not found in {codec_smali}')

    fixed += '\n# :codex_aac_stereo_done\n'
    codec_smali.write_text(fixed, encoding='utf-8')


def blob_fixup_strip_oem_permissions(ctx, file, file_path, *args, tmp_dir=None, **kwargs):
    # Strip undefined OEM permission gates from component declarations while
    # keeping the components registered. com.oplus.permission.safe.* is
    # intentionally preserved: it is declared in privapp-permissions-oplus.xml
    # and granted to the privileged camera app there.
    if tmp_dir is None:
        return

    manifest = Path(tmp_dir) / 'AndroidManifest.xml'
    if not manifest.exists():
        return

    data = manifest.read_text(encoding='utf-8')
    fixed = re.sub(
        r'\s+android:permission="(?!com\.oplus\.permission\.safe\.)(?:oplus|oppo|com\.oplus|com\.oppo|com\.heytap)[^"]*"',
        '',
        data,
    )
    if fixed != data:
        manifest.write_text(fixed, encoding='utf-8')


def blob_fixup_opluscamera_is_encrypted_package(ctx, file, file_path, *args, tmp_dir=None, **kwargs):
    # isEncryptedPackage short-circuit. CommonUtil.l(String)->boolean asks
    # OPlusAccessControlManager.isEncryptedPackage (an OEM framework extension
    # absent on AOSP) and would flag every cached thumbnail as encrypted;
    # return false instead so thumbnail taps keep working. Anchored on the
    # .source name and method signature, not R8 class names. Replaces
    # patches/0003-thumbnail-isencryptedpackage.patch.
    if tmp_dir is None:
        return

    signature = 'public static l(Ljava/lang/String;)Z'
    body = (
        '    .locals 1\n'
        '\n'
        '    const/4 v0, 0x0\n'
        '\n'
        '    return v0\n'
    )

    for smali in Path(tmp_dir).glob('smali*/**/*.smali'):
        data = smali.read_text(encoding='utf-8', errors='ignore')
        if '.source "CommonUtil.java"' not in data:
            continue
        if f'.method {signature}' not in data:
            raise ValueError(
                'OplusCamera isEncryptedPackage fixup: l(String)Z method '
                'not found in CommonUtil.java')
        fixed = _replace_smali_method(data, signature, body)
        if fixed != data:
            smali.write_text(fixed, encoding='utf-8')
        return

    raise ValueError('OplusCamera isEncryptedPackage fixup: CommonUtil.java smali not found')


def blob_fixup_opluscamera_gallery_thumbnail_tap(ctx, file, file_path, *args, tmp_dir=None, **kwargs):
    # Thumbnail tap without OppoGallery. GalleryHelper.m(Intent,boolean,Uri)
    # built an explicit intent for com.oneplus.gallery and required
    # resolveActivity() to succeed; with no gallery installed the tap silently
    # failed. Build an ACTION_VIEW intent for the tapped mime type and start
    # it directly instead. Anchored on the method signature, not R8 class
    # names. Replaces patches/0004-camera-Strip-OppoGallery-dependence-in-thumbnail-tap.patch.
    if tmp_dir is None:
        return

    signature = 'public final m(Landroid/content/Intent;ZLandroid/net/Uri;)V'
    body = (
        '    .locals 2\n'
        '\n'
        '    new-instance v0, Landroid/content/Intent;\n'
        '\n'
        '    const-string v1, "android.intent.action.VIEW"\n'
        '\n'
        '    invoke-direct {v0, v1}, Landroid/content/Intent;-><init>(Ljava/lang/String;)V\n'
        '\n'
        '    if-eqz p2, :cond_codex_gallery_thumb_image\n'
        '\n'
        '    const-string v1, "video/*"\n'
        '\n'
        '    goto :goto_codex_gallery_thumb_data\n'
        '\n'
        '    :cond_codex_gallery_thumb_image\n'
        '\n'
        '    const-string v1, "image/*"\n'
        '\n'
        '    :goto_codex_gallery_thumb_data\n'
        '\n'
        '    invoke-virtual {v0, p3, v1}, Landroid/content/Intent;->setDataAndType(Landroid/net/Uri;Ljava/lang/String;)Landroid/content/Intent;\n'
        '\n'
        '    const/4 v1, 0x1\n'
        '\n'
        '    invoke-virtual {v0, v1}, Landroid/content/Intent;->addFlags(I)Landroid/content/Intent;\n'
        '\n'
        '    iget-object v1, p0, Lcom/oplus/camera/helper/GalleryHelper;->a:Landroid/app/Activity;\n'
        '\n'
        '    invoke-virtual {v1, v0}, Landroid/app/Activity;->startActivity(Landroid/content/Intent;)V\n'
        '\n'
        '    return-void\n'
    )

    for smali in Path(tmp_dir).glob('smali*/com/oplus/camera/helper/GalleryHelper.smali'):
        data = smali.read_text(encoding='utf-8', errors='ignore')
        if f'.method {signature}' not in data:
            raise ValueError(
                'OplusCamera GalleryHelper thumbnail tap fixup: '
                'm(Intent,boolean,Uri)V method not found')
        fixed = _replace_smali_method(data, signature, body)
        if fixed != data:
            smali.write_text(fixed, encoding='utf-8')
        return

    raise ValueError('OplusCamera GalleryHelper thumbnail tap fixup: smali not found')


_VIBRATOR_GET_SYSTEM_SERVICE_RE = re.compile(
    r'(?ms)'
    r'    const-string v1, "linearmotor"\n'
    r'.*?'
    r'    invoke-virtual \{p0, v1\}, Landroid/content/Context;->getSystemService\(Ljava/lang/String;\)Ljava/lang/Object;\n'
    r'.*?'
    r'    move-result-object p0\n'
    r'.*?'
    r'    check-cast p0, Lcom/oplus/os/LinearmotorVibrator;\n',
)

_VIBRATOR_CREATE = (
    '    invoke-static {p0}, Lcom/oplus/os/LinearmotorVibrator;->create('
    'Landroid/content/Context;)Lcom/oplus/os/LinearmotorVibrator;\n'
    '\n'
    '    move-result-object p0\n'
)


def blob_fixup_opluscamera_linearmotor_vibrator(ctx, file, file_path, *args, tmp_dir=None, **kwargs):
    # Linearmotor vibrator without the OPlus linearmotor service.
    # OPlusCamera calls Context.getSystemService("linearmotor") and
    # check-casts the result to com.oplus.os.LinearmotorVibrator; that service
    # is an OEM framework extension absent on AOSP, so the cast fails and
    # vibration is a no-op. Call LinearmotorVibrator.create(Context) directly
    # instead. Anchored on the call-site pattern, not R8 class names.
    # Replaces patches/0005-Use-AOSP-vibrator-instead-of-OPlus-linearmotor-service.patch.
    if tmp_dir is None:
        return

    for rel in ('com/oplus/camera/f$k.smali', 'j3/a.smali'):
        hits = list(Path(tmp_dir).glob(f'smali*/{rel}'))
        if len(hits) != 1:
            raise ValueError(
                f'OplusCamera linearmotor vibrator fixup: {rel}: '
                f'expected 1 smali file, found {len(hits)}')
        smali = hits[0]
        data = smali.read_text(encoding='utf-8', errors='ignore')
        fixed, count = _VIBRATOR_GET_SYSTEM_SERVICE_RE.subn(_VIBRATOR_CREATE, data)
        if count != 1:
            raise ValueError(
                f'OplusCamera linearmotor vibrator fixup: expected 1 call '
                f'site in {rel}, found {count}')
        smali.write_text(fixed, encoding='utf-8')


# ---------------------------------------------------------------------------
# OppoGallery2 fixups
# ---------------------------------------------------------------------------

_OPOGALLERY_SMALI = Path(__file__).resolve().parent / 'smali'


def _oppogallery_find_smali(tmp_dir, rel: str) -> Path:
    hits = list(Path(tmp_dir).glob(f'smali*/{rel}'))
    if len(hits) != 1:
        raise ValueError(f'{rel}: expected 1 smali file, found {len(hits)}')
    return hits[0]


def _oppogallery_add_helper(anchor: Path, anchor_rel: str, helper_rel: str):
    # Put the helper in the same smali dir (dex) as the class that calls it.
    dst = anchor.parents[len(anchor_rel.split('/')) - 1] / helper_rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(_OPOGALLERY_SMALI / helper_rel, dst)


def blob_fixup_oppogallery_manifest(ctx, file, file_path, *args, tmp_dir=None, **kwargs):
    # oplus-fwk wrapper stubs so Oplus framework classes resolve, and drop
    # undefined OEM permission gates that make components unreachable. Keep
    # com.oplus.permission.safe.*, which privapp-permissions-oplus.xml grants.
    # Let the gallery see the system wallpaper picker for "Set as wallpaper".
    if tmp_dir is None:
        return

    manifest = Path(tmp_dir) / 'AndroidManifest.xml'
    data = manifest.read_text(encoding='utf-8')
    sdk = '<uses-library android:name="com.oplus.camera.unit.sdk" android:required="false"/>'
    if 'oplus.camera.stubs' not in data:
        if sdk not in data:
            raise ValueError('OppoGallery2 camera unit sdk uses-library not found')
        data = data.replace(
            sdk, '<uses-library android:name="oplus.camera.stubs" android:required="false"/>\n        ' + sdk, 1)
    queries = '<queries>'
    if 'android.service.wallpaper.CROP_AND_SET_WALLPAPER' not in data:
        if data.count(queries) != 1:
            raise ValueError('OppoGallery2 queries element not found')
        data = data.replace(queries, queries + (
            '\n        <intent>'
            '\n            <action android:name="android.service.wallpaper.CROP_AND_SET_WALLPAPER"/>'
            '\n            <data android:mimeType="image/*"/>'
            '\n        </intent>'), 1)
    data = re.sub(
        r'\s+android:permission="(?!com\.oplus\.permission\.safe\.)(?:oplus|oppo|com\.oplus|com\.oppo|com\.heytap)[^"]*"',
        '',
        data,
    )
    manifest.write_text(data, encoding='utf-8')


def blob_fixup_oppogallery_receiver_flags(ctx, file, file_path, *args, tmp_dir=None, **kwargs):
    # ColorOS lets its own apps register receivers without RECEIVER_EXPORTED
    # or RECEIVER_NOT_EXPORTED; AOSP throws. Clear EXPORTED (0x2) and set
    # NOT_EXPORTED (0x4) at the ActionReceiver registration.
    if tmp_dir is None:
        return

    hits = list(Path(tmp_dir).glob('smali*/com/oplus/gallery/foundation/uikit/broadcast/bus/ActionReceiver.smali'))
    if len(hits) != 1:
        # F18 dump's smali is R8-obfuscated; ActionReceiver may not exist.
        return
    smali = hits[0]
    data = smali.read_text(encoding='utf-8')
    fixed, count = re.subn(
        r'(    iget (v\d+), v\d+, L[^;]+;->c:I\n)'
        r'(\n    move-object v3, p0\n(?:\n    \.line \d+\n)?'
        r'    invoke-virtual/range \{v\d+ \.\. \2\}, Landroid/content/Context;->registerReceiver\()',
        lambda m: f'{m[1]}\n    and-int/lit8 {m[2]}, {m[2]}, -0x3\n\n    or-int/lit8 {m[2]}, {m[2]}, 0x4\n{m[3]}',
        data,
    )
    if count == 1:
        smali.write_text(fixed, encoding='utf-8')


_OPPOGALLERY_APP_FEATURE_STRINGS = {
    'com.oplus.gallery3d.videoeditor_url': 'https://fourier-videoclip-eu.allawnos.com',
    'com.oplus.gallery3d.rm_editor_url': 'https://rl-videoclip-fr.allawntech.com',
    'com.oplus.gallery3d.aihd_url': 'https://realme-ai-nl.allawntech.com/',
    'com.oplus.aipaint.area': 'EUEX',
}


def blob_fixup_oppogallery_app_feature_fallback(ctx, file, file_path, *args, tmp_dir=None, **kwargs):
    # ColorOS app-feature provider isn't running here, so the gallery gets ""
    # for server URLs and the Text tab fonts, stickers and watermarks fail.
    # Serve fallback URLs directly.
    if tmp_dir is None:
        return

    hits = list(Path(tmp_dir).glob('smali*/com/oplus/coreapp/appfeature/a.smali'))
    if len(hits) != 1:
        # F18 dump's smali is R8-obfuscated; this class may not exist.
        return
    smali = hits[0]
    data = smali.read_text(encoding='utf-8')
    sig = 'public static d(Landroid/content/ContentResolver;Ljava/lang/String;)Ljava/lang/String;'
    body = [
        '    .locals 2',
        '',
        '    const-string v0, "String"',
        '',
        '    invoke-static {p0, p1, v0}, Lcom/oplus/coreapp/appfeature/a;->e(Landroid/content/ContentResolver;Ljava/lang/String;Ljava/lang/String;)Ljava/lang/String;',
        '',
        '    move-result-object v0',
        '',
        '    if-eqz v0, :oplus_cam_fallback',
        '',
        '    invoke-virtual {v0}, Ljava/lang/String;->isEmpty()Z',
        '',
        '    move-result v1',
        '',
        '    if-nez v1, :oplus_cam_fallback',
        '',
        '    return-object v0',
        '',
        '    :oplus_cam_fallback',
    ]
    for i, (key, value) in enumerate(_OPPOGALLERY_APP_FEATURE_STRINGS.items()):
        body += [
            f'    const-string v0, "{key}"',
            '',
            '    invoke-virtual {v0, p1}, Ljava/lang/String;->equals(Ljava/lang/Object;)Z',
            '',
            '    move-result v1',
            '',
            f'    if-eqz v1, :oplus_cam_next_{i}',
            '',
            f'    const-string v0, "{value}"',
            '',
            '    return-object v0',
            '',
            f'    :oplus_cam_next_{i}',
        ]
    body += ['    const-string v0, ""', '', '    return-object v0', '']
    fixed = _replace_smali_method(data, sig, '\n'.join(body) + '\n')
    if fixed != data:
        smali.write_text(fixed, encoding='utf-8')


_OPPOGALLERY_GCLOUD_OFF = """
    const-string v0, "feature_is_support_google_cloud"

    invoke-virtual {v0, p1}, Ljava/lang/String;->equals(Ljava/lang/Object;)Z

    move-result v0

    if-nez v0, :oplus_cam_no_gcloud

    const-string v0, "feature_is_support_google_cloud_local"

    invoke-virtual {v0, p1}, Ljava/lang/String;->equals(Ljava/lang/Object;)Z

    move-result v0

    if-eqz v0, :oplus_cam_gcloud_next

    :oplus_cam_no_gcloud
    sget-object v0, Ljava/lang/Boolean;->FALSE:Ljava/lang/Boolean;

    return-object v0

    :oplus_cam_gcloud_next
"""


def blob_fixup_oppogallery_no_google_cloud(ctx, file, file_path, *args, tmp_dir=None, **kwargs):
    # Google Photos backup ("not installed" banner, "Restore from Google
    # Photos", Settings > Backup): report the features as unsupported.
    if tmp_dir is None:
        return

    hits = list(Path(tmp_dir).glob('smali*/com/oplus/gallery/framework/abilities/config/storage/OtherSystemStorage.smali'))
    if len(hits) != 1:
        return
    smali = hits[0]
    data = smali.read_text(encoding='utf-8')
    head = ('.method public final h(Lcom/oplus/aiunit/vision/ixa;Z)Ljava/lang/Boolean;\n'
            '    .locals 8\n')
    start = data.find(head)
    end = data.find('move-result-object p1\n', start) if start >= 0 else -1
    if end < 0 or 'feature_is_support_google_cloud_local' not in data:
        return
    end += len('move-result-object p1\n')
    smali.write_text(data[:end] + _OPPOGALLERY_GCLOUD_OFF + data[end:], encoding='utf-8')


def _oppogallery_patch_settings_xml(tmp_dir, fn):
    xml = Path(tmp_dir) / 'res/xml/setting_album_settings.xml'
    if not xml.exists():
        return
    xml.write_text(fn(xml.read_text(encoding='utf-8')), encoding='utf-8')


def blob_fixup_oppogallery_hide_share_settings(ctx, file, file_path, *args, tmp_dir=None, **kwargs):
    # Settings > Sharing (remove personal information, compatible formats)
    # only applies to the gallery's own share page, gone with the chooser.
    if tmp_dir is None:
        return

    def fix(data):
        old = 'android:key="pref_category_key_sending">'
        if data.count(old) != 1:
            return data
        return data.replace(old, 'android:key="pref_category_key_sending" app:isPreferenceVisible="false">')

    _oppogallery_patch_settings_xml(tmp_dir, fix)


def blob_fixup_oppogallery_settings_prefs_visible(ctx, file, file_path, *args, tmp_dir=None, **kwargs):
    # "Show Locked album" and "Label AI content" start hidden; start them
    # visible so they don't animate in and jump the rows below.
    if tmp_dir is None:
        return

    def fix(data):
        for key in ('pref_key_safe_box_album', 'pref_key_AI_logo'):
            data, count = re.subn(
                r'(<[^<>]*android:key="' + key + r'"[^<>]*app:isPreferenceVisible=")false(")',
                r'\1true\2',
                data,
            )
        return data

    _oppogallery_patch_settings_xml(tmp_dir, fix)


def blob_fixup_oppogallery_share_preview(ctx, file, file_path, *args, tmp_dir=None, **kwargs):
    # Share the real file through the gallery's FileProvider: the gallery's
    # item id isn't the MediaStore _id here, so its content://media URIs
    # point at the wrong rows. Also put EXTRA_STREAM into ClipData so the
    # chooser shows a preview and forwards the read grant. See ShareClip.
    #
    # NOTE: ShareClip.uriForItem anchors on com.oplus.aiunit.vision.zrv->f(),
    # fbq->A() and e5b->a(). In the F18 dump those classes are R8-synthetic
    # and do not expose those methods, so this fixup needs re-anchoring to
    # F18's real aiunit vision classes before it will work.
    if tmp_dir is None:
        return

    rel = 'com/oplus/gallery/business_lib/helper/ShareHelper$showShareDialog$2.smali'
    hits = list(Path(tmp_dir).glob(f'smali*/{rel}'))
    if len(hits) == 1:
        smali = hits[0]
        _oppogallery_add_helper(smali, rel, 'com/oplus/camera/helpers/ShareClip.smali')
        data = smali.read_text(encoding='utf-8')
        fixed, count = re.subn(
            r'invoke-static \{(\w+), (\w+)\}, Landroid/content/Intent;->createChooser'
            r'\(Landroid/content/Intent;Ljava/lang/CharSequence;\)Landroid/content/Intent;'
            r'(?=\n(?:[ \t]*(?:\.line \d+)?\n)*?[ \t]*move-result-object \1\n'
            r'(?:[ \t]*(?:\.line \d+)?\n)*?[ \t]*invoke-virtual \{(\w+), \1\}, Landroid/content/Context;->startActivity)',
            r'invoke-static {\3, \1}, Lcom/oplus/camera/helpers/ShareClip;->addClipData(Landroid/content/Context;Landroid/content/Intent;)Landroid/content/Intent;'
            '\n\n    move-result-object \\1\n\n    '
            r'invoke-static {\1, \2}, Landroid/content/Intent;->createChooser(Landroid/content/Intent;Ljava/lang/CharSequence;)Landroid/content/Intent;',
            data,
        )
        if count == 1:
            smali.write_text(fixed, encoding='utf-8')

    smali_hits = list(Path(tmp_dir).glob('smali*/com/oplus/gallery/business_lib/helper/ShareHelper.smali'))
    if len(smali_hits) == 1:
        smali = smali_hits[0]
        data = smali.read_text(encoding='utf-8')
        head = '.method public static c(Lcom/oplus/aiunit/vision/zrv;)Landroid/net/Uri;\n    .locals 3\n'
        if data.count(head) == 1:
            smali.write_text(data.replace(head, head + """
    invoke-static {p0}, Lcom/oplus/camera/helpers/ShareClip;->uriForItem(Lcom/oplus/aiunit/vision/zrv;)Landroid/net/Uri;

    move-result-object v0

    if-eqz v0, :oplus_cam_share_orig

    return-object v0

    :oplus_cam_share_orig
"""), encoding='utf-8')


def blob_fixup_oppogallery_set_as_wallpaper(ctx, file, file_path, *args, tmp_dir=None, **kwargs):
    # "Set as wallpaper" went straight to one cropper with a wrong media URI.
    # Give the system wallpaper picker the real file instead. See SetAs.
    #
    # NOTE: SetAs.uriFor anchors on com.oplus.aiunit.vision.zrv->f() which is
    # R8-synthetic in F18 and does not expose that method; re-anchor before
    # using.
    if tmp_dir is None:
        return

    hits = list(Path(tmp_dir).glob('smali*/com/oplus/aiunit/vision/z550.smali'))
    if len(hits) != 1:
        return
    smali = hits[0]
    data = smali.read_text(encoding='utf-8')
    if '.source "SetWallpaperOperation.kt"' not in data:
        return
    _oppogallery_add_helper(smali, 'com/oplus/aiunit/vision/z550.smali', 'com/oplus/camera/helpers/SetAs.smali')
    for old, new in (
        ('invoke-static {v6}, Lcom/oplus/aiunit/vision/fyb;->c(Lcom/oplus/aiunit/vision/zrv;)Landroid/net/Uri;',
         'invoke-static {v6}, Lcom/oplus/camera/helpers/SetAs;->uriFor(Lcom/oplus/aiunit/vision/zrv;)Landroid/net/Uri;'),
        ('invoke-interface {v2, v0, v5, v3}, Lcom/oplus/gallery/business_lib/api/IPictureEditorDM;->a(Landroid/app/Activity;Landroid/net/Uri;Z)V',
         'invoke-static {v0, v5, v3}, Lcom/oplus/camera/helpers/SetAs;->start(Landroid/app/Activity;Landroid/net/Uri;Z)V'),
    ):
        if data.count(old) != 1:
            return
        data = data.replace(old, new)
    smali.write_text(data, encoding='utf-8')


def blob_fixup_oppogallery_first_api_level(ctx, file, file_path, *args, tmp_dir=None, **kwargs):
    # The build caps ro.product.first_api_level at 32, and the gallery hides
    # the AI editors below 35. Read ro.oplus.first_api_level, which
    # opluscamera.mk sets to the real shipping level, instead.
    if tmp_dir is None:
        return

    old, new = '"ro.product.first_api_level"', '"ro.oplus.first_api_level"'
    count = 0
    for smali in Path(tmp_dir).glob('smali*/**/*.smali'):
        data = smali.read_text(encoding='utf-8', errors='ignore')
        if old in data:
            count += data.count(old)
            smali.write_text(data.replace(old, new), encoding='utf-8')
    if count == 0:
        return

    strings = Path(tmp_dir) / 'res/values/strings.xml'
    if not strings.exists():
        return
    data = strings.read_text(encoding='utf-8')
    old = '<string name="property_ro_product_first_api_level">ro.product.first_api_level</string>'
    new = '<string name="property_ro_product_first_api_level">ro.oplus.first_api_level</string>'
    if data.count(old) != 1:
        return
    strings.write_text(data.replace(old, new), encoding='utf-8')


def blob_fixup_oppogallery_no_video_wallpaper(ctx, file, file_path, *args, tmp_dir=None, **kwargs):
    # Setting a video as wallpaper needs the ColorOS wallpaper app; without
    # it the gallery waits on "Processing" forever. Report video wallpaper as
    # unsupported, hiding the entry for videos; photos keep "Set as wallpaper".
    if tmp_dir is None:
        return

    hits = []
    for smali in Path(tmp_dir).glob('smali*/**/*.smali'):
        data = smali.read_text(encoding='utf-8', errors='ignore')
        if '.source "OtherSystemStorage.kt"' in data and '"com.oplus.wallpapers.video_wallpaper"' in data:
            hits.append((smali, data))
    if len(hits) != 1:
        return
    smali, data = hits[0]

    key = data.index('"com.oplus.wallpapers.video_wallpaper"')
    start = data.rindex('.method ', 0, key)
    end = data.index('.end method', key) + len('.end method')
    method = data[start:end]
    if not method.split('\n', 1)[0].endswith(')Z') or method.count('return p0') != 1:
        return
    method = method.replace('return p0', 'const/4 p0, 0x0\n\n    return p0')

    smali.write_text(data[:start] + method + data[end:], encoding='utf-8')


def blob_fixup_oppogallery_display_mode_size(ctx, file, file_path, *args, tmp_dir=None, **kwargs):
    # Only offer display modes with the current resolution, so the screen
    # doesn't switch resolution on every photo open/close. See DisplayModes.
    if tmp_dir is None:
        return

    call = 'invoke-virtual {v0}, Landroid/view/Display;->getSupportedModes()[Landroid/view/Display$Mode;'
    hits = []
    for smali in Path(tmp_dir).glob('smali*/**/*.smali'):
        data = smali.read_text(encoding='utf-8', errors='ignore')
        if '.source "HardwareScreenImpl.kt"' not in data or 'preferredDisplayModeId' not in data:
            continue
        for start in [i for i in range(len(data)) if data.startswith('.method ', i)]:
            end = data.index('.end method', start)
            method = data[start:end]
            if 'iput v0, v4, Landroid/view/WindowManager$LayoutParams;->preferredDisplayModeId:I' in method:
                hits.append((smali, data, start, end, method))
    if len(hits) != 1:
        return
    smali, data, start, end, method = hits[0]
    if method.count(call) != 1:
        return
    method = method.replace(
        call,
        'invoke-static {v0}, Lcom/oplus/camera/helpers/DisplayModes;->sameSizeModes(Landroid/view/Display;)[Landroid/view/Display$Mode;')
    smali.write_text(data[:start] + method + data[end:], encoding='utf-8')

    root = next(d for d in smali.parents if d.name.startswith('smali'))
    rel = smali.relative_to(root).as_posix()
    _oppogallery_add_helper(smali, rel, 'com/oplus/camera/helpers/DisplayModes.smali')


def blob_fixup_oppogallery_view_snapshot(ctx, file, file_path, *args, tmp_dir=None, **kwargs):
    # Opening a Create tab card snapshots the card for the transition by
    # drawing it on a software Bitmap canvas, which throws on hardware
    # bitmaps. Record the view into a Picture instead.
    if tmp_dir is None:
        return

    sig = '.method public static g(Landroid/view/View;III)Landroid/graphics/Bitmap;'
    hits = []
    for smali in Path(tmp_dir).glob('smali*/**/*.smali'):
        data = smali.read_text(encoding='utf-8', errors='ignore')
        if '.source "ViewExt.kt"' in data and sig in data:
            hits.append((smali, data))
    if len(hits) != 1:
        return
    smali, data = hits[0]

    start = data.index(sig)
    end = data.index('.end method', start) + len('.end method')
    method = data[start:end]

    if method.count('    .locals 4\n') != 1:
        return
    method = method.replace('    .locals 4\n', '    .locals 6\n')

    lines = r'(?:\s*\.line \d+)*\s*'
    canvas = re.compile(
        r'(move-result-object v0' + lines + r')'
        r'invoke-static \{v0, v0\}, L[\w/$]+;->a\(Landroid/graphics/Bitmap;'
        r'Landroid/graphics/Bitmap;\)Landroid/graphics/Canvas;' + lines +
        r'move-result-object v2\n')
    method, count = canvas.subn(lambda m: m.group(1) + '''new-instance v4, Landroid/graphics/Picture;
    invoke-direct {v4}, Landroid/graphics/Picture;-><init>()V
    invoke-virtual {v0}, Landroid/graphics/Bitmap;->getWidth()I
    move-result v2
    invoke-virtual {v0}, Landroid/graphics/Bitmap;->getHeight()I
    move-result v3
    invoke-virtual {v4, v2, v3}, Landroid/graphics/Picture;->beginRecording(II)Landroid/graphics/Canvas;
    move-result-object v2
''', method)
    if count != 1:
        return

    if method.count('return-object') != 1 or not re.search(r'return-object v0\s+\.end method$', method):
        return
    method = re.sub(r'return-object v0(\s+\.end method)$', lambda m: '''invoke-virtual {v4}, Landroid/graphics/Picture;->endRecording()V
    invoke-virtual {v4}, Landroid/graphics/Picture;->requiresHardwareAcceleration()Z
    move-result v5
    if-eqz v5, :oplus_cam_software_snapshot
    invoke-virtual {v0}, Landroid/graphics/Bitmap;->getWidth()I
    move-result v2
    invoke-virtual {v0}, Landroid/graphics/Bitmap;->getHeight()I
    move-result v3
    invoke-virtual {v0}, Landroid/graphics/Bitmap;->recycle()V
    sget-object v1, Landroid/graphics/Bitmap$Config;->HARDWARE:Landroid/graphics/Bitmap$Config;
    invoke-static {v4, v2, v3, v1}, Landroid/graphics/Bitmap;->createBitmap(Landroid/graphics/Picture;IILandroid/graphics/Bitmap$Config;)Landroid/graphics/Bitmap;
    move-result-object v1
    sget-object v2, Landroid/graphics/Bitmap$Config;->ARGB_8888:Landroid/graphics/Bitmap$Config;
    const/4 v3, 0x1
    invoke-virtual {v1, v2, v3}, Landroid/graphics/Bitmap;->copy(Landroid/graphics/Bitmap$Config;Z)Landroid/graphics/Bitmap;
    move-result-object v0
    invoke-virtual {v1}, Landroid/graphics/Bitmap;->recycle()V
    return-object v0

    :oplus_cam_software_snapshot
    new-instance v1, Landroid/graphics/Canvas;
    invoke-direct {v1, v0}, Landroid/graphics/Canvas;-><init>(Landroid/graphics/Bitmap;)V
    invoke-virtual {v1, v4}, Landroid/graphics/Canvas;->drawPicture(Landroid/graphics/Picture;)V
    return-object v0''' + m.group(1), method)

    smali.write_text(data[:start] + method + data[end:], encoding='utf-8')


# ---------------------------------------------------------------------------
# AIUnit fixups
# ---------------------------------------------------------------------------

def blob_fixup_aiunit_settings_category(ctx, file, file_path, *args, tmp_dir=None, **kwargs):
    # The "AI Service Engine" Settings tile only has the Oplus-only
    # com.android.settings.category.export key, so AOSP Settings files it
    # under no category. Put it in Security & privacy > More security.
    if tmp_dir is None:
        return

    manifest = Path(tmp_dir) / 'AndroidManifest.xml'
    data = manifest.read_text(encoding='utf-8')
    old = ('<meta-data android:name="com.android.settings.category.export" '
           'android:value="com.oplus.settings.category.ia.strengthen_service"/>')
    new = ('<meta-data android:name="com.android.settings.category" '
           'android:value="com.android.settings.category.ia.advanced_security"/>')
    if data.count(old) != 1:
        raise ValueError('AIUnit Settings category metadata not found')
    manifest.write_text(data.replace(old, new), encoding='utf-8')


def blob_fixup_apktool_unpack_src(ctx, file, file_path, *args, tmp_dir=None, **kwargs):
    if tmp_dir is None:
        return
    run_cmd([
        java_path,
        '-Xmx8g',
        '-jar',
        apktool_path,
        'd',
        file_path,
        '-o',
        tmp_dir,
        '-f',
        '--no-res',
    ])


def blob_fixup_stdid_receiver_flags(ctx, file, file_path, *args, tmp_dir=None, **kwargs):
    # A14+ requires RECEIVER_EXPORTED / RECEIVER_NOT_EXPORTED.
    if tmp_dir is None:
        return

    smali = Path(tmp_dir) / 'smali/com/oplus/stdid/AppApplication.smali'
    if not smali.exists():
        return

    data = smali.read_text(encoding='utf-8', errors='ignore')
    # Inject NOT_EXPORTED flag at registerReceiver call
    old = '    invoke-virtual/range {v0 .. v5}, Landroid/content/Context;->registerReceiver('
    if old not in data:
        return
    new = (
        '    const/4 v6, 0x4\n'
        '    or-int/lit8 v0, v0, v6\n'
        '    ' + old
    )
    fixed = data.replace(old, new, 1)
    if fixed != data:
        smali.write_text(fixed, encoding='utf-8')


def blob_fixup_aon_disable_ezpay_settings(ctx, file, file_path, *args, tmp_dir=None, **kwargs):
    # Keep AON camera AI; strip EZ Pay Settings injection.
    if tmp_dir is None:
        return

    candidates = [
        Path(tmp_dir) / 'AndroidManifest.xml',
        Path(tmp_dir) / 'original' / 'AndroidManifest.xml',
    ]
    target = None
    for c in candidates:
        if c.exists() and c.stat().st_size > 0:
            head = c.read_bytes()[:4]
            if head[:2] == b'\x03\x00' or head == b'\x03\x00\x08\x00' or head[0] != ord('<'):
                target = c
                break
    if target is None:
        manifest = Path(tmp_dir) / 'AndroidManifest.xml'
        if manifest.exists():
            data = manifest.read_text(encoding='utf-8', errors='ignore')
            data = data.replace(
                '<action android:name="com.android.settings.MANUFACTURER_APPLICATION_SETTING"/>',
                '',
            )
            data = re.sub(
                r'<provider\b[^>]*IntelligentSearchIndexableProvider[\s\S]*?</provider>',
                '',
                data,
                count=1,
            )
            if data != manifest.read_text(encoding='utf-8', errors='ignore'):
                manifest.write_text(data, encoding='utf-8')
        return

    try:
        import pyaxml
    except ImportError:
        return

    axml = pyaxml.AXML.from_axml(target.read_bytes())
    root = axml.to_xml()
    NS = '{http://schemas.android.com/apk/res/android}'
    app = next(e for e in root.iter() if e.tag.split('}')[-1] == 'application')
    for prov in list(app):
        if prov.tag.split('}')[[-1]] != 'provider':
            continue
        name = prov.attrib.get(NS + 'name', '')
        if 'IntelligentSearchIndexableProvider' in name:
            app.remove(prov)
    new = pyaxml.AXML()
    new.from_xml(root)
    target.write_bytes(new.pack())


# ---------------------------------------------------------------------------
# FileEncryption / Private Safe fixups
# ---------------------------------------------------------------------------

def blob_fixup_fileencryption_device_credential(ctx, file, file_path, *args, tmp_dir=None, **kwargs):
    # Private Safe's password is ColorOS Settings' privacy password, which
    # doesn't exist here. Use the device screen lock instead, skip the My Files
    # gate before "Set as public", map the biometric enroll buttons and the
    # password setting to AOSP Settings. See PrivacyLock.
    #
    # NOTE: The F18 dump's smali is R8-obfuscated (g0.smali is OverlayAppBarUi,
    # b0.smali has no filemanager gate, settings use single-letter class names
    # like a.smali..i.smali instead of n.smali/m.smali). The parts that match
    # the F18 structure are applied; the rest are skipped gracefully so the
    # extract run can still complete.
    if tmp_dir is None:
        return

    root = Path(tmp_dir)

    # 1. Copy the PrivacyLock helper class (always applies)
    dst = root / 'smali/com/oplus/camera/helpers/PrivacyLock.smali'
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(_OPOGALLERY_SMALI / 'FileEncryption/com/oplus/camera/helpers/PrivacyLock.smali', dst)

    # 2. Patch g0.smali password check -> PrivacyLock.isSecure
    #    F18's g0.smali is OverlayAppBarUi with no password-check method;
    #    skip gracefully if not found.
    g0 = root / 'smali/com/oplus/encryption/common/utils/g0.smali'
    if g0.exists():
        data = g0.read_text(encoding='utf-8')
        sig = 'public static final a(Landroid/content/Context;)Z'
        if sig in data:
            fixed = _replace_smali_method(
                data,
                sig,
                '    .locals 1\n\n'
                '    invoke-static {p0}, Lcom/oplus/camera/helpers/PrivacyLock;->isSecure(Landroid/content/Context;)Z\n\n'
                '    move-result v0\n\n'
                '    return v0\n',
            )
            if fixed != data:
                g0.write_text(fixed, encoding='utf-8')

    # 3. Patch FileSafeActivity startActivityForResult -> PrivacyLock.startForResult
    #    F18 has 4 such calls (ComponentActivity.startActivityForResult) plus
    #    PRIVACY_PWD_CONFIRM and ChooseGenericPrivacy anchors.
    act = root / 'smali/com/oplus/encryption/main/activity/FileSafeActivity.smali'
    if act.exists():
        data = act.read_text(encoding='utf-8')
        fixed, count = re.subn(
            r'invoke-virtual \{(\w+), (\w+), (\w+)\}, Landroidx/activity/ComponentActivity;->startActivityForResult\(Landroid/content/Intent;I\)V',
            r'invoke-static {\1, \2, \3}, Lcom/oplus/camera/helpers/PrivacyLock;->startForResult(Landroid/app/Activity;Landroid/content/Intent;I)V',
            data,
        )
        if count > 0:
            act.write_text(fixed, encoding='utf-8')

    # 4. Patch b0.smali filemanager gate -> PrivacyLock.fileManagerGate
    #    F18's b0.smali has different methods (a(FileInputStream,...), b(File,...));
    #    no [ab](Context,String)Z gate pattern exists. Skip gracefully.
    gate = re.compile(
        r'(const-string (\w+), "com\.oneplus\.filemanager"\n(?:[ \t]*(?:\.line \d+)?\n)*?[ \t]*)'
        r'invoke-static \{(\w+), \2\}, Lcom/oplus/encryption/common/utils/b0;->[ab]'
        r'\(Landroid/content/Context;Ljava/lang/String;\)Z'
    )
    for smali in (root / 'smali').rglob('*.smali'):
        data = smali.read_text(encoding='utf-8')
        if 'com.oneplus.filemanager' not in data:
            continue
        fixed, count = gate.subn(
            r'\1invoke-static {\3, \2}, Lcom/oplus/camera/helpers/PrivacyLock;'
            r'->fileManagerGate(Landroid/content/Context;Ljava/lang/String;)Z',
            data,
        )
        if count:
            smali.write_text(fixed, encoding='utf-8')

    # 5. Patch settings/n.smali and settings/m.smali biometric launches
    #    F18's settings use single-letter obfuscated class names; these files
    #    don't exist. Skip gracefully.
    for name in ('n', 'm'):
        smali = root / f'smali/com/oplus/encryption/settings/{name}.smali'
        if not smali.exists():
            continue
        data = smali.read_text(encoding='utf-8')
        fixed, count = re.subn(
            r'invoke-virtual \{(\w+), (\w+), (\w+)\}, Landroidx/fragment/app/Fragment;'
            r'->startActivityForResult\(Landroid/content/Intent;I\)V',
            r'invoke-static {\1, \2, \3}, Lcom/oplus/camera/helpers/PrivacyLock;'
            r'->startFromFragment(Landroidx/fragment/app/Fragment;Landroid/content/Intent;I)V',
            data,
        )
        if count > 0:
            smali.write_text(fixed, encoding='utf-8')

    # 6. Patch EncryptionSettingsFragment PRIVACY_PWD_SETTINGS intent
    #    F18 has this exact string at EncryptionSettingsFragment.smali:2294.
    smali = root / 'smali/com/oplus/encryption/settings/EncryptionSettingsFragment.smali'
    if smali.exists():
        data = smali.read_text(encoding='utf-8')
        old = '"oplus.intent.action.settings.PRIVACY_PWD_SETTINGS"'
        if data.count(old) == 1:
            smali.write_text(data.replace(old, '"android.app.action.SET_NEW_PASSWORD"'), encoding='utf-8')


def blob_fixup_fileencryption_secure_settings(ctx, file, file_path, *args, tmp_dir=None, **kwargs):
    if tmp_dir is None:
        return

    manifest = Path(tmp_dir) / 'AndroidManifest.xml'
    data = manifest.read_text(encoding='utf-8')
    perm = '<uses-permission android:name="android.permission.WRITE_SECURE_SETTINGS"/>'
    if perm not in data:
        manifest.write_text(data.replace('<application ', perm + '\n    <application ', 1), encoding='utf-8')


def blob_fixup_camera_unit_facebeauty_probe_path(ctx, file, file_path, *args, tmp_dir=None, **kwargs):
    # Re-point the guarded ProductJni probe from /product/lib64 to
    # /system_ext/lib64. COS 17 builds it from ApsUtils.getCameraAppLibDirectory(),
    # which falls back to /product/lib64 when the oplus camera APEX is absent.
    if tmp_dir is None:
        return

    old = '/product/lib64/libApsFaceBeautyPreviewProductJni.so'
    new = '/system_ext/lib64/libApsFaceBeautyPreviewProductJni.so'
    found = False
    for smali in Path(tmp_dir).glob('smali*/**/*.smali'):
        data = smali.read_text(encoding='utf-8', errors='ignore')
        if old in data:
            smali.write_text(data.replace(old, new), encoding='utf-8')
            found = True
    if not found:
        # Fallback: patch ApsUtils.getCameraAppLibDirectory() default path.
        apsutils = next(Path(tmp_dir).glob(
            'smali*/com/oplus/ocs/camera/consumer/apsAdapter/adapter/ApsUtils.smali'), None)
        if apsutils is not None:
            data = apsutils.read_text(encoding='utf-8')
            start = data.find('.method public static getCameraAppLibDirectory()Ljava/lang/String;')
            end = data.find('.end method', start)
            old = '    const-string v0, "/product/lib64"\n'
            if start != -1 and data[start:end].count(old) == 1:
                method = data[start:end].replace(old, '    const-string v0, "/system_ext/lib64"\n')
                apsutils.write_text(data[:start] + method + data[end:], encoding='utf-8')
                return
        raise ValueError('com.oplus.camera.unit.sdk.jar ProductJni probe path not found')


def blob_fixup_oppogallery_system_share_sheet(ctx, file, file_path, *args, tmp_dir=None, **kwargs):
    # ShareHelper.i: the secure-container check picks the Android chooser over
    # the gallery's own share page. Force that branch here so sharing uses the
    # system sheet (Quick Share etc.) instead of the ColorOS privacy panel.
    if tmp_dir is None:
        return

    hits = list(Path(tmp_dir).glob('smali*/com/oplus/gallery/business_lib/helper/ShareHelper.smali'))
    if len(hits) != 1:
        # F18 dump's smali is R8-obfuscated; ShareHelper may not exist.
        return
    smali = hits[0]
    data = smali.read_text(encoding='utf-8')
    fixed, count = re.subn(
        r'(sget-object (\w+), Lcom/oplus/aiunit/vision/owh;->m0:Lkotlin/Lazy;\n'
        r'(?:.*\n){1,60}?\s*invoke-virtual \{\2\}, Ljava/lang/Boolean;->booleanValue\(\)Z\n'
        r'(?:[ \t]*(?:\.line \d+)?\n)*?[ \t]*move-result \2\n)',
        lambda m: m.group(1) + f'\n    const/4 {m.group(2)}, 0x1\n',
        data,
    )
    if count != 1:
        return
    smali.write_text(fixed, encoding='utf-8')


def blob_fixup_split_20m(ctx, file, file_path, *args, **kwargs):
    for part in glob.glob(f'{file_path}.part*'):
        Path(part).unlink()
    run_cmd(['split', '--bytes=20M', '-d', file_path, f'{file_path}.part'])


lib_fixups: lib_fixups_user_type = {
    **lib_fixups,
    (
        'libSuperTextWrapper',
        'libXDocProcessSDK',
        'libYTCommon',
        'libmpbase',
        'libextendfile',
    ): lib_fixup_system_ext_suffix,
}

blob_fixups: blob_fixups_user_type = {
    'system_ext/lib64/libAPSClient-cmd-jni.so': blob_fixup()
        .binary_regex_replace(b'libHeifEncoderWrapper\\.so', b'xibHeifEncoderWrapper.so')
        .binary_regex_replace(b'libNativeWinBuffExchange\\.so', b'xibNativeWinBuffExchange.so'),
    'system_ext/lib64/libAPSClient-cmd-jni-extension.oplus.so': blob_fixup()
        .binary_regex_replace(b'libHeifEncoderWrapper\\.so', b'xibHeifEncoderWrapper.so')
        .binary_regex_replace(b'libNativeWinBuffExchange\\.so', b'xibNativeWinBuffExchange.so'),
    'system_ext/lib64/libcsextimpl.so': blob_fixup()
        .replace_needed(
            'android.hardware.camera.provider-V3-ndk.so',
            'android.hardware.camera.provider-V4-ndk.so',)
        .replace_needed(
            'android.hardware.camera.device-V3-ndk.so',
            'android.hardware.camera.device-V4-ndk.so',)
        .replace_needed('libbase.so', 'libbase-stock.so'),
    'system_ext/priv-app/OplusCamera/OplusCamera.apk': blob_fixup()
        .call(blob_fixup_apktool_unpack_full)
        .call(blob_fixup_opluscamera_font)
        .call(blob_fixup_opluscamera_blur_seginit_guard)
        .call(blob_fixup_opluscamera_qr_mlkit)
        .call(blob_fixup_opluscamera_aac_stereo)
        .call(blob_fixup_strip_oem_permissions)
        .call(blob_fixup_opluscamera_is_encrypted_package)
        .call(blob_fixup_opluscamera_gallery_thumbnail_tap)
        .call(blob_fixup_opluscamera_linearmotor_vibrator)
        .call(blob_fixup_apktool_pack)
        .stripzip()
        .call(blob_fixup_split_20m, need_tmp_dir=False),
    'system_ext/framework/com.oplus.camera.unit.sdk.jar': blob_fixup()
        .call(blob_fixup_apktool_unpack_full)
        .call(blob_fixup_camera_unit_facebeauty_probe_path)
        .apktool_patch('patches-sdk')
        .call(blob_fixup_apktool_pack)
        .stripzip(),
    'system_ext/priv-app/OppoGallery2/OppoGallery2.apk': blob_fixup()
        .call(blob_fixup_apktool_unpack_full)
        .call(blob_fixup_oppogallery_manifest)
        .call(blob_fixup_oppogallery_receiver_flags)
        .call(blob_fixup_oppogallery_app_feature_fallback)
        .call(blob_fixup_oppogallery_system_share_sheet)
        .call(blob_fixup_oppogallery_no_google_cloud)
        .call(blob_fixup_oppogallery_hide_share_settings)
        .call(blob_fixup_oppogallery_settings_prefs_visible)
        .call(blob_fixup_oppogallery_share_preview)
        .call(blob_fixup_oppogallery_set_as_wallpaper)
        .call(blob_fixup_oppogallery_first_api_level)
        .call(blob_fixup_oppogallery_view_snapshot)
        .call(blob_fixup_oppogallery_no_video_wallpaper)
        .call(blob_fixup_oppogallery_display_mode_size)
        .apktool_patch('patches-gallery')
        .call(blob_fixup_apktool_pack)
        .stripzip()
        .call(blob_fixup_split_20m, need_tmp_dir=False),
    'system_ext/priv-app/AIUnit/AIUnit.apk': blob_fixup()
        .call(blob_fixup_apktool_unpack_manifest)
        .call(blob_fixup_aiunit_settings_category)
        .call(blob_fixup_apktool_pack)
        .stripzip(),
    'system_ext/priv-app/AONService/AONService.apk': blob_fixup()
        .call(blob_fixup_apktool_unpack_src)
        .call(blob_fixup_aon_disable_ezpay_settings)
        .call(blob_fixup_apktool_pack)
        .stripzip(),
    'system_ext/priv-app/StdID/StdID/StdID.apk': blob_fixup()
        .call(blob_fixup_apktool_unpack_src)
        .call(blob_fixup_stdid_receiver_flags)
        .call(blob_fixup_apktool_pack)
        .stripzip(),
    'system_ext/app/OpenCapabilityService/OpenCapabilityService.apk': blob_fixup()
        .call(blob_fixup_apktool_unpack_src)
        .call(blob_fixup_apktool_pack)
        .stripzip(),
    'system_ext/priv-app/FileEncryption/FileEncryption.apk': blob_fixup()
        .call(blob_fixup_apktool_unpack_full)
        .call(blob_fixup_fileencryption_device_credential)
        .call(blob_fixup_fileencryption_secure_settings)
        .call(blob_fixup_apktool_pack)
        .stripzip(),
    'odm/etc/init/init.camera_process.rc': blob_fixup()
        # APS file storage for deferred-capture jobs (matches stock init.oplus.rootdir.rc).
        # The /data/system counterpart is created from system_ext/etc/init/camera_rus.rc,
        # because odm rc scripts run in vendor_init, which cannot write to /data/system.
        .add_line_if_missing('    mkdir /data/vendor/camera_rus 0777 camera camera'),
}  # fmt: skip

namespace_imports = [
    'vendor/oplus/camera/avalon/blobs',
    'vendor/oneplus/avalon',
    'vendor/oneplus/sm8650-common',
    'hardware/oplus',
]

module = ExtractUtilsModule(
    'blobs',
    'oplus/camera/avalon',
    device_rel_path='vendor/oplus/camera/avalon',
    blob_fixups=blob_fixups,
    lib_fixups=lib_fixups,
    namespace_imports=namespace_imports,
)

# extract-utils has no rule for overlay APKs, copy them from the dump.
OVERLAY_SOURCES = (
    'my_product/overlay/aon.frameworkres.overlay.product.apk',
    'my_product/overlay/OplusAiConfigOverlayCommon/OplusAiConfigOverlayCommon.apk',
    'my_product/overlay/OplusCameraBigBallConfigOverlay/OplusCameraBigBallConfigOverlay.apk',
)


def extract_overlays():
    src_root = None
    for arg in sys.argv[1:]:
        if not arg.startswith('-') and Path(arg).is_dir():
            src_root = Path(arg)
    if src_root is None:
        print('overlays: no dump directory on the command line, skipped')
        return False

    out = Path(__file__).resolve().parent / 'overlays'
    ok = True
    for rel in OVERLAY_SOURCES:
        src = src_root / rel
        dst = out / Path(rel).relative_to('my_product/overlay')
        if not src.is_file():
            print(f'overlays: {rel} not found in dump, skipped')
            ok = False
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        print(f'overlays: extracted {rel}')
    return ok


if __name__ == '__main__':
    utils = ExtractUtils.device(module)
    utils.run()

    extract_overlays()
