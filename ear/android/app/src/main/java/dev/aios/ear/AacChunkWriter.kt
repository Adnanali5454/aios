package dev.aios.ear

import android.media.MediaCodec
import android.media.MediaCodecInfo
import android.media.MediaFormat
import java.io.File
import java.io.OutputStream
import java.security.MessageDigest

/**
 * PCM16 mono 16 kHz -> AAC-LC (MediaCodec, ~32 kbps) -> ADTS frames -> AES-GCM stream on disk.
 * sha256 is computed over the plaintext ADTS bytes, i.e. exactly what the server receives.
 */
class AacChunkWriter(val file: File, bitrate: Int = 32_000) {
    private val codec: MediaCodec = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_AUDIO_AAC)
    private val out: OutputStream = Crypto.encryptingStream(file)
    private val sha = MessageDigest.getInstance("SHA-256")
    private val info = MediaCodec.BufferInfo()
    private var ptsUs = 0L
    var bytesWritten = 0L; private set
    var samplesIn = 0L; private set

    init {
        val fmt = MediaFormat.createAudioFormat(MediaFormat.MIMETYPE_AUDIO_AAC, SAMPLE_RATE, 1).apply {
            setInteger(MediaFormat.KEY_AAC_PROFILE, MediaCodecInfo.CodecProfileLevel.AACObjectLC)
            setInteger(MediaFormat.KEY_BIT_RATE, bitrate)
            setInteger(MediaFormat.KEY_MAX_INPUT_SIZE, 16384)
        }
        codec.configure(fmt, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
        codec.start()
    }

    fun write(pcm: ShortArray, n: Int = pcm.size) {
        var off = 0
        while (off < n) {
            val inIdx = codec.dequeueInputBuffer(10_000)
            if (inIdx >= 0) {
                val buf = codec.getInputBuffer(inIdx)!!
                buf.clear()
                buf.order(java.nio.ByteOrder.nativeOrder())   // PCM16 must be little-endian; ByteBuffer defaults to big
                val count = minOf(n - off, buf.remaining() / 2)
                for (i in 0 until count) buf.putShort(pcm[off + i])
                codec.queueInputBuffer(inIdx, 0, count * 2, ptsUs, 0)
                ptsUs += count * 1_000_000L / SAMPLE_RATE
                samplesIn += count
                off += count
            }
            drain(false)
        }
    }

    private fun drain(eos: Boolean) {
        while (true) {
            val idx = codec.dequeueOutputBuffer(info, if (eos) 10_000 else 0)
            if (idx == MediaCodec.INFO_TRY_AGAIN_LATER) { if (!eos) return else continue }
            if (idx < 0) continue   // format changed etc.
            val ob = codec.getOutputBuffer(idx)!!
            if (info.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG == 0 && info.size > 0) {
                val frame = ByteArray(info.size)
                ob.position(info.offset); ob.get(frame)
                val hdr = adts(frame.size + 7)
                sha.update(hdr); sha.update(frame)
                out.write(hdr); out.write(frame)
                bytesWritten += frame.size + 7
            }
            val end = info.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM != 0
            codec.releaseOutputBuffer(idx, false)
            if (end) return
        }
    }

    /** Finish the stream; returns hex sha256 of the plaintext .aac. */
    fun close(): String {
        val inIdx = codec.dequeueInputBuffer(100_000)
        if (inIdx >= 0) codec.queueInputBuffer(inIdx, 0, 0, ptsUs, MediaCodec.BUFFER_FLAG_END_OF_STREAM)
        drain(true)
        codec.stop(); codec.release()
        out.close()
        return sha.digest().joinToString("") { "%02x".format(it) }
    }

    fun abort() {
        runCatching { codec.stop(); codec.release() }
        runCatching { out.close() }
        file.delete()
    }

    private fun adts(len: Int): ByteArray {
        val profile = 2        // AAC LC
        val freqIdx = 8        // 16000 Hz
        val chan = 1
        return byteArrayOf(
            0xFF.toByte(), 0xF1.toByte(),
            (((profile - 1) shl 6) + (freqIdx shl 2) + (chan shr 2)).toByte(),
            (((chan and 3) shl 6) + (len shr 11)).toByte(),
            ((len and 0x7FF) shr 3).toByte(),
            (((len and 7) shl 5) + 0x1F).toByte(),
            0xFC.toByte()
        )
    }

    companion object { const val SAMPLE_RATE = 16_000 }
}
