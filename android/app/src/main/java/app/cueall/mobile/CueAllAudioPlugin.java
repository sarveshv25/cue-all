package app.cueall.mobile;

import android.content.Context;
import android.media.AudioDeviceInfo;
import android.media.AudioManager;
import android.os.Build;

import com.getcapacitor.JSArray;
import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;

/**
 * Native Android AAudio + Bluetooth LE Audio / Dual-A2DP Router bridge.
 * Forces A2DP/BLE stereo mode by stopping Bluetooth SCO/HFP telephony routing.
 */
@CapacitorPlugin(name = "CueAllAudio")
public class CueAllAudioPlugin extends Plugin {

    @PluginMethod
    public void enforceA2dp(PluginCall call) {
        AudioManager am = (AudioManager) getContext().getSystemService(Context.AUDIO_SERVICE);
        JSObject ret = new JSObject();
        if (am == null) {
            ret.put("hfpProtected", false);
            call.resolve(ret);
            return;
        }
        try {
            // Keep communications / HFP SCO inactive so bandwidth stays in high-bitrate A2DP / LE Audio stereo
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                am.clearCommunicationDevice();
            }
            if (am.isBluetoothScoOn()) {
                am.setBluetoothScoOn(false);
                am.stopBluetoothSco();
            }
            am.setMode(AudioManager.MODE_NORMAL);

            JSArray outputs = new JSArray();
            for (AudioDeviceInfo dev : am.getDevices(AudioManager.GET_DEVICES_OUTPUTS)) {
                int type = dev.getType();
                boolean isBt = (type == AudioDeviceInfo.TYPE_BLUETOOTH_A2DP)
                        || (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S && type == AudioDeviceInfo.TYPE_BLE_HEADSET)
                        || (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S && type == AudioDeviceInfo.TYPE_BLE_SPEAKER);
                if (isBt) {
                    JSObject item = new JSObject();
                    item.put("id", dev.getId());
                    item.put("name", dev.getProductName().toString());
                    item.put("sampleRate", 48000);
                    item.put("type", type);
                    outputs.put(item);
                }
            }
            ret.put("hfpProtected", true);
            ret.put("ringCapFrames", 384);
            ret.put("devices", outputs);
        } catch (Exception ex) {
            ret.put("hfpProtected", false);
            ret.put("error", ex.getMessage());
        }
        call.resolve(ret);
    }
}
