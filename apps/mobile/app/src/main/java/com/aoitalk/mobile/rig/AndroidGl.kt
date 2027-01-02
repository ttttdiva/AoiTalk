package com.aoitalk.mobile.rig

import android.graphics.BitmapFactory
import android.opengl.GLES30 as GL
import android.opengl.GLUtils
import java.nio.ByteBuffer
import java.nio.ByteOrder

/** Only the WebGL operations used by the signed playback module are exposed. */
internal class AndroidGl(private val textures: List<RigTexture>) {
    private val owner = Thread.currentThread()
    private val result = IntArray(1)
    private var scratch = ByteBuffer.allocateDirect(4096).order(ByteOrder.nativeOrder())

    private fun upload(index: Int, target: Int, level: Int) {
        val source = textures[index]
        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeByteArray(source.bytes, 0, source.bytes.size, bounds)
        require(bounds.outWidth == source.width && bounds.outHeight == source.height)
        GL.glGetIntegerv(GL.GL_MAX_TEXTURE_SIZE, result, 0)
        require(source.width <= result[0] && source.height <= result[0])
        val bitmap = requireNotNull(BitmapFactory.decodeByteArray(source.bytes, 0, source.bytes.size,
            BitmapFactory.Options().apply {
                inPremultiplied = true
                inPreferredConfig = android.graphics.Bitmap.Config.ARGB_8888
            }))
        try {
            check(!bitmap.hasAlpha() || bitmap.isPremultiplied)
            GLUtils.texImage2D(target, level, bitmap, 0)
            check(GL.glGetError() == GL.GL_NO_ERROR)
        } finally {
            bitmap.recycle()
        }
    }

    private fun packed(bytes: ByteArray): ByteBuffer {
        if (scratch.capacity() < bytes.size)
            scratch = ByteBuffer.allocateDirect(bytes.size).order(ByteOrder.nativeOrder())
        scratch.clear()
        scratch.put(bytes)
        scratch.flip()
        return scratch
    }

    fun invoke(a: Array<Any?>): Any? {
        check(owner === Thread.currentThread())
        fun i(n: Int) = if (a[n] == null) 0 else (a[n] as Number).toInt()
        fun f(n: Int) = (a[n] as Number).toFloat()
        when (a[0]) {
            "createShader" -> return GL.glCreateShader(i(1))
            "createProgram" -> return GL.glCreateProgram()
            "getUniformLocation" -> return GL.glGetUniformLocation(i(1), a[2] as String)
            "getAttribLocation" -> return GL.glGetAttribLocation(i(1), a[2] as String)
            "getShaderInfoLog" -> return GL.glGetShaderInfoLog(i(1))
            "getProgramInfoLog" -> return GL.glGetProgramInfoLog(i(1))
            "shaderSource" -> GL.glShaderSource(i(1), a[2] as String)
            "compileShader" -> GL.glCompileShader(i(1))
            "attachShader" -> GL.glAttachShader(i(1), i(2))
            "detachShader" -> GL.glDetachShader(i(1), i(2))
            "linkProgram" -> GL.glLinkProgram(i(1))
            "useProgram" -> GL.glUseProgram(i(1))
            "deleteShader" -> GL.glDeleteShader(i(1))
            "deleteProgram" -> GL.glDeleteProgram(i(1))
            "getShaderParameter" -> { GL.glGetShaderiv(i(1), i(2), result, 0); return result[0] != 0 }
            "getProgramParameter" -> { GL.glGetProgramiv(i(1), i(2), result, 0); return result[0] != 0 }
            "getParameter" -> { GL.glGetIntegerv(i(1), result, 0); return result[0] }
            "createVertexArray" -> { GL.glGenVertexArrays(1, result, 0); return result[0] }
            "createBuffer" -> { GL.glGenBuffers(1, result, 0); return result[0] }
            "createTexture" -> { GL.glGenTextures(1, result, 0); return result[0] }
            "deleteVertexArray" -> GL.glDeleteVertexArrays(1, intArrayOf(i(1)), 0)
            "deleteBuffer" -> GL.glDeleteBuffers(1, intArrayOf(i(1)), 0)
            "deleteTexture" -> GL.glDeleteTextures(1, intArrayOf(i(1)), 0)
            "bindVertexArray" -> GL.glBindVertexArray(i(1))
            "bindBuffer" -> GL.glBindBuffer(i(1), i(2))
            "bindTexture" -> GL.glBindTexture(i(1), i(2))
            "activeTexture" -> GL.glActiveTexture(i(1))
            "enableVertexAttribArray" -> GL.glEnableVertexAttribArray(i(1))
            "vertexAttribPointer" -> GL.glVertexAttribPointer(i(1), i(2), i(3), a[4] as Boolean, i(5), i(6))
            "bufferData" -> {
                val bytes = a[2] as ByteArray
                GL.glBufferData(i(1), bytes.size, packed(bytes), i(3))
            }
            "bufferSubData" -> {
                val bytes = a[3] as ByteArray
                GL.glBufferSubData(i(1), i(2), bytes.size, packed(bytes))
            }
            "upload" -> upload(i(3) - 1, i(1), i(2))
            "generateMipmap" -> GL.glGenerateMipmap(i(1))
            "texParameteri" -> GL.glTexParameteri(i(1), i(2), i(3))
            "viewport" -> GL.glViewport(i(1), i(2), i(3), i(4))
            "clearColor" -> GL.glClearColor(f(1), f(2), f(3), f(4))
            "clearStencil" -> GL.glClearStencil(i(1))
            "clear" -> GL.glClear(i(1))
            "colorMask" -> GL.glColorMask(a[1] as Boolean, a[2] as Boolean, a[3] as Boolean, a[4] as Boolean)
            "stencilMask" -> GL.glStencilMask(i(1))
            "stencilFunc" -> GL.glStencilFunc(i(1), i(2), i(3))
            "stencilOp" -> GL.glStencilOp(i(1), i(2), i(3))
            "enable" -> GL.glEnable(i(1))
            "disable" -> GL.glDisable(i(1))
            "blendFunc" -> GL.glBlendFunc(i(1), i(2))
            "uniform1i" -> GL.glUniform1i(i(1), i(2))
            "uniform1f" -> GL.glUniform1f(i(1), f(2))
            "uniform4fv" -> GL.glUniform4f(i(1), f(2), f(3), f(4), f(5))
            "drawElements" -> GL.glDrawElements(i(1), i(2), i(3), i(4))
            else -> error("Unsupported GL command")
        }
        return null
    }
}
