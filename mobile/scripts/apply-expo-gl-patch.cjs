// Expo GL 16.0.10: keep its SurfaceTexture alive while EGL teardown runs off the UI thread.
// Fail closed on dependency drift so a new Expo version cannot silently lose the fix.
const fs = require("node:fs");
const path = require("node:path");
const root = path.resolve(__dirname, "..", "node_modules", "expo-gl");
const version = JSON.parse(fs.readFileSync(path.join(root, "package.json"), "utf8")).version;
if (version !== "16.0.10") throw new Error(`Expo GL patch expects 16.0.10, found ${version}`);
const replacements = [
  [
    "GLView.kt",
    "  private var glContext = GLContext(\n    appContext\n      .registry\n      .getModule<GLObjectManagerModule>()\n  )",
    "  private val glManager = appContext.registry.getModule<GLObjectManagerModule>()\n  private var glContext = GLContext(glManager)"
  ],
  [
    "GLView.kt",
    "  override fun onSurfaceTextureDestroyed(surface: SurfaceTexture): Boolean {\n    glContext.destroy()\n\n    // reset flag, so the context will be recreated when the new surface is available\n    onSurfaceCreateWasCalled = false\n    return true\n  }",
    "  @Synchronized\n  override fun onSurfaceTextureDestroyed(surface: SurfaceTexture): Boolean {\n    // The GL thread can be blocked in an EGL driver call. Never join it on the UI\n    // thread; retain the SurfaceTexture until that thread has actually stopped.\n    val retiredContext = glContext\n    glContext = GLContext(glManager)\n    onSurfaceCreateWasCalled = false\n    onSurfaceTextureWasCalledWithZeroSize = false\n    Thread({\n      retiredContext.destroy()\n      surface.release()\n    }, \"ExpoGL-surface-cleanup\").start()\n    return false\n  }"
  ],
  [
    "GLView.kt",
    "    glContext.initialize(surfaceTexture, enableExperimentalWorkletSupport) {\n      onSurfaceCreate(OnSurfaceCreateRecord(exglContextId))\n    }",
    "    val initializingContext = glContext\n    initializingContext.initialize(surfaceTexture, enableExperimentalWorkletSupport) {\n      synchronized(this@GLView) {\n        if (glContext === initializingContext) {\n          onSurfaceCreate(OnSurfaceCreateRecord(initializingContext.contextId))\n        }\n      }\n    }"
  ],
  [
    "GLView.kt",
    "  private val exglContextId: Int\n    get() = glContext.contextId\n\n",
    ""
  ],
  [
    "GLContext.java",
    "  private int mEXGLCtxId = -1;",
    "  private int mEXGLCtxId = -1;\n  private boolean mDestroyed = false;"
  ],
  [
    "GLContext.java",
    "        long jsContextRef = jsContextProvider.getJavaScriptContextRef();\n        synchronized (uiManager) {\n          if (jsContextRef != 0) {\n            EXGLContextPrepare(jsContextRef, mEXGLCtxId, glContext);\n          }\n        }\n        if (enableExperimentalWorkletSupport) {\n          uiManager.runOnUiQueueThread(new Runnable() {\n            @Override\n            public void run() {\n              EXGLContextPrepareWorklet(mEXGLCtxId);\n              mManager.saveContext(glContext);\n              completionCallback.run();\n            }\n          });\n        } else {\n          mManager.saveContext(glContext);\n          completionCallback.run();\n        }",
    "        synchronized (glContext) {\n          if (mDestroyed) return;\n          long jsContextRef = jsContextProvider.getJavaScriptContextRef();\n          synchronized (uiManager) {\n            if (jsContextRef != 0) {\n              EXGLContextPrepare(jsContextRef, mEXGLCtxId, glContext);\n            }\n          }\n          if (enableExperimentalWorkletSupport) {\n            uiManager.runOnUiQueueThread(new Runnable() {\n              @Override\n              public void run() {\n                synchronized (glContext) {\n                  if (mDestroyed) return;\n                  EXGLContextPrepareWorklet(mEXGLCtxId);\n                  mManager.saveContext(glContext);\n                  completionCallback.run();\n                }\n              }\n            });\n          } else {\n            mManager.saveContext(glContext);\n            completionCallback.run();\n          }\n        }"
  ],
  [
    "GLContext.java",
    "  public void destroy() {\n    if (mGLThread != null) {\n      mManager.deleteContextWithId(mEXGLCtxId);\n      EXGLContextDestroy(mEXGLCtxId);\n\n      try {\n        mGLThread.interrupt();\n        mGLThread.join();\n      } catch (InterruptedException e) {\n        Log.e(\"EXGL\", \"Can't interrupt GL thread.\", e);\n      }\n      mGLThread = null;\n    }\n  }",
    "  public void destroy() {\n    final GLThread retiredThread;\n    synchronized (this) {\n      if (mDestroyed) return;\n      mDestroyed = true;\n      retiredThread = mGLThread;\n      mGLThread = null;\n    }\n    if (retiredThread != null) {\n      mManager.deleteContextWithId(mEXGLCtxId);\n      EXGLContextDestroy(mEXGLCtxId);\n      retiredThread.interrupt();\n      boolean interrupted = false;\n      while (retiredThread.isAlive()) {\n        try {\n          retiredThread.join();\n        } catch (InterruptedException e) {\n          interrupted = true;\n        }\n      }\n      if (interrupted) Thread.currentThread().interrupt();\n    }\n  }"
  ],
  [
    "GLContext.java",
    "  private boolean mDestroyed = false;",
    "  private boolean mDestroyed = false;\n  // EGL_DEFAULT_DISPLAY is shared by every GLView and headless context in this\n  // process. eglTerminate invalidates all of them, so only the last owner may\n  // terminate it, including while an older view is being destroyed off-thread.\n  private static final Object EGL_DISPLAY_LOCK = new Object();\n  private static int sEGLDisplayUsers = 0;"
  ],
  [
    "GLContext.java",
    "    private SurfaceTexture mSurfaceTexture;\n\n    private static final int EGL_CONTEXT_CLIENT_VERSION",
    "    private SurfaceTexture mSurfaceTexture;\n    private boolean mDisplayAcquired = false;\n\n    private static final int EGL_CONTEXT_CLIENT_VERSION"
  ],
  [
    "GLContext.java",
    "      initEGL();\n\n      while (true) {\n        try {\n          makeEGLContextCurrent();\n          mEventQueue.take().run();\n          checkEGLError();\n        } catch (InterruptedException e) {\n          break;\n        }\n      }\n\n      deinitEGL();",
    "      try {\n        initEGL();\n        while (true) {\n          try {\n            makeEGLContextCurrent();\n            mEventQueue.take().run();\n            checkEGLError();\n          } catch (InterruptedException e) {\n            break;\n          }\n        }\n      } finally {\n        deinitEGL();\n      }"
  ],
  [
    "GLContext.java",
    "      int[] version = new int[2];\n      if (!mEGL.eglInitialize(mEGLDisplay, version)) {\n        throw new RuntimeException(\"eglInitialize failed \" + GLUtils.getEGLErrorString(mEGL.eglGetError()));\n      }",
    "      synchronized (EGL_DISPLAY_LOCK) {\n        if (sEGLDisplayUsers == 0) {\n          int[] version = new int[2];\n          if (!mEGL.eglInitialize(mEGLDisplay, version)) {\n            throw new RuntimeException(\"eglInitialize failed \" + GLUtils.getEGLErrorString(mEGL.eglGetError()));\n          }\n        }\n        sEGLDisplayUsers++;\n        mDisplayAcquired = true;\n      }"
  ],
  [
    "GLContext.java",
    "    private void deinitEGL() {\n      makeEGLContextCurrent();\n      destroySurface(mEGLSurface);\n      checkEGLError();\n      mEGL.eglDestroyContext(mEGLDisplay, mEGLContext);\n      checkEGLError();\n      mEGL.eglTerminate(mEGLDisplay);\n      checkEGLError();\n    }",
    "    private void deinitEGL() {\n      if (!mDisplayAcquired) return;\n      try {\n        boolean hasContext = mEGLContext != null && mEGLContext != EGL10.EGL_NO_CONTEXT;\n        boolean hasSurface = mEGLSurface != null && mEGLSurface != EGL10.EGL_NO_SURFACE;\n        if (hasContext && hasSurface) {\n          try {\n            makeEGLContextCurrent();\n          } catch (RuntimeException e) {\n            Log.e(\"EXGL\", \"Cannot make context current during teardown\", e);\n          }\n        }\n        if (hasSurface) {\n          destroySurface(mEGLSurface);\n          checkEGLError();\n        }\n        if (hasContext) {\n          mEGL.eglDestroyContext(mEGLDisplay, mEGLContext);\n          checkEGLError();\n        }\n      } finally {\n        synchronized (EGL_DISPLAY_LOCK) {\n          mDisplayAcquired = false;\n          if (--sEGLDisplayUsers == 0) {\n            mEGL.eglTerminate(mEGLDisplay);\n            checkEGLError();\n          }\n        }\n      }\n    }"
  ],
  [
    "GLObjectManagerModule.kt",
    "  private fun getContextWithId(exglCtxId: Int): GLContext? {",
    "  @Synchronized\n  private fun getContextWithId(exglCtxId: Int): GLContext? {"
  ],
  [
    "GLObjectManagerModule.kt",
    "  fun saveContext(glContext: GLContext) {",
    "  @Synchronized\n  fun saveContext(glContext: GLContext) {"
  ],
  [
    "GLObjectManagerModule.kt",
    "  fun deleteContextWithId(exglCtxId: Int) {",
    "  @Synchronized\n  fun deleteContextWithId(exglCtxId: Int) {"
  ]
];
const base = path.join(root, "android", "src", "main", "java", "expo", "modules", "gl");
const files = new Map();
for (const [name, before, after] of replacements) {
  const target = path.join(base, name);
  let source = files.get(target) ?? fs.readFileSync(target, "utf8").replace(/\r\n/g, "\n");
  if (source.includes(after)) continue;
  if (source.split(before).length !== 2) throw new Error(`Expo GL patch does not match ${name}`);
  source = source.replace(before, after);
  files.set(target, source);
}
for (const [target, source] of files) fs.writeFileSync(target, source, "utf8");
console.log("Expo GL surface teardown patch applied");
