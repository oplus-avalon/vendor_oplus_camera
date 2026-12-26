LOCAL_PATH := $(call my-dir)

# OnePlus Gallery and AIUnit load their native libraries from their own
# app lib dir (system_ext/priv-app/<app>/lib/arm64). The QNN runtime in
# /odm is outside a system_ext app's linker namespace, and AIUnit's libs
# ship beside its APK, not inside it. Install real copies there.
define oplus-priv-app-lib
include $$(CLEAR_VARS)
LOCAL_MODULE := $(3)_$(2)_app_lib
LOCAL_MODULE_CLASS := SHARED_LIBRARIES
LOCAL_MODULE_SUFFIX := .so
LOCAL_MODULE_STEM := $(3)
LOCAL_MODULE_TAGS := optional
LOCAL_SRC_FILES := proprietary/system_ext/priv-app/$(1)/lib/arm64/$(3).so
LOCAL_MODULE_PATH := $$(TARGET_OUT_SYSTEM_EXT)/priv-app/$(1)/lib/arm64
LOCAL_CHECK_ELF_FILES := false
LOCAL_STRIP_MODULE := false
include $$(BUILD_PREBUILT)
endef

OPLUS_GALLERY_APP_LIBS := \
    libQnnHtp \
    libQnnHtpPrepare \
    libQnnHtpV73CalculatorStub \
    libQnnHtpV73Stub \
    libQnnSaver \
    libQnnSystem

OPLUS_AIUNIT_APP_LIBS := \
    libaiunit_base_jni \
    libaiunit_framework \
    libaiunit_framework_jni \
    libaiunit_sdk_core \
    libc++ \
    libc++_shared \
    libcore_tokenizers \
    libdatastore_shared_counter \
    libdmabufheap \
    libopencv_java4

$(foreach lib,$(OPLUS_GALLERY_APP_LIBS),$(eval $(call oplus-priv-app-lib,OppoGallery2,gallery,$(lib))))
$(foreach lib,$(OPLUS_AIUNIT_APP_LIBS),$(eval $(call oplus-priv-app-lib,AIUnit,aiunit,$(lib))))
