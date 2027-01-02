package com.aoitalk.mobile

import okhttp3.Dns
import okhttp3.OkHttpClient
import java.io.IOException
import java.net.InetAddress
import java.net.Proxy
import java.net.ProxySelector
import java.net.SocketAddress
import java.net.URI
import java.net.UnknownHostException

// Android network security XML cannot describe CIDRs. Use a distinct reserved
// name per IP for connection pooling, and keep the original HTTP authority.
private const val SUFFIX = ".route.aoitalk.invalid"

internal fun privateRoute(host: String): InetAddress? {
    val parts = host.split('.')
    if (parts.size != 4) return null
    val ip = parts.map { part ->
        part.toIntOrNull()?.takeIf { it in 0..255 && it.toString() == part } ?: return null
    }
    val (a, b) = ip
    if (!(a == 10 || (a == 172 && b in 16..31) || (a == 192 && b == 168) ||
            (a == 100 && b in 64..127))) return null
    return InetAddress.getByAddress(ByteArray(4) { ip[it].toByte() })
}

internal fun OkHttpClient.withLocalRoutes(): OkHttpClient {
    val original = this
    return newBuilder().proxy(null).proxySelector(object : ProxySelector() {
        override fun select(uri: URI): List<Proxy> =
            if (uri.host?.endsWith(SUFFIX) == true) listOf(Proxy.NO_PROXY)
            else original.proxy?.let { listOf(it) } ?: original.proxySelector.select(uri)
        override fun connectFailed(uri: URI, sa: SocketAddress, ioe: IOException) {
            if (uri.host?.endsWith(SUFFIX) != true) original.proxySelector.connectFailed(uri, sa, ioe)
        }
    }).dns(object : Dns {
        override fun lookup(hostname: String): List<InetAddress> {
            if (!hostname.endsWith(SUFFIX)) return original.dns.lookup(hostname)
            return listOf(privateRoute(hostname.removeSuffix(SUFFIX)) ?: throw UnknownHostException())
        }
    }).addInterceptor { chain ->
        val request = chain.request()
        val url = request.url
        if (url.isHttps || url.host == "127.0.0.1") return@addInterceptor chain.proceed(request)
        if (privateRoute(url.host) == null) throw IOException("invalid local address")
        val host = if (url.port == 80) url.host else "${url.host}:${url.port}"
        val local = request.newBuilder().url(url.newBuilder().host(url.host + SUFFIX).build())
            .header("Host", host).build()
        chain.proceed(local).newBuilder().request(request).build()
    }.build()
}
