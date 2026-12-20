use serde::Serialize;

#[derive(Serialize)]
pub struct CameraIdentity { pub device_id: String }

pub fn serial(value: &str) -> Result<String,String> {
    let value=value.trim();
    if !(8..=32).contains(&value.len()) || !value.bytes().all(|c|c.is_ascii_alphanumeric()) {
        return Err("S/N camera chưa hợp lệ. Dùng mã trên nhãn camera Imou.".into());
    }
    Ok(value.to_ascii_uppercase())
}

pub fn parse(value: &str) -> Result<CameraIdentity,String> {
    if value.len()>4096 { return Err("QR không phải nhãn camera Imou.".into()); }
    let keys=["SN","DEVICEID","DEVICE_ID","SERIAL","SERIALNUMBER"];
    let mut candidate=None;
    if let Ok(serde_json::Value::Object(fields))=serde_json::from_str(value) {
        candidate=fields.into_iter().find_map(|(k,v)| if keys.contains(&k.to_ascii_uppercase().as_str()) { v.as_str().map(str::to_owned) } else {None});
    }
    if candidate.is_none() {
        candidate=value.trim().trim_matches(|c| c=='{' || c=='}').split([',',';','\n','&']).find_map(|part| {
            let (key,value)=part.split_once(':').or_else(||part.split_once('='))?;
            keys.contains(&key.trim().trim_matches('"').to_ascii_uppercase().as_str()).then(||value.trim().trim_matches(['"','\'']).to_owned())
        });
    }
    if candidate.is_none() {
        if let Ok(url)=reqwest::Url::parse(value) {candidate=url.query_pairs().find_map(|(k,v)|keys.contains(&k.to_ascii_uppercase().as_str()).then(||v.into_owned()));}
    }
    let device_id=serial(candidate.as_deref().unwrap_or(value)).map_err(|_|"Không đọc được S/N camera. Chọn QR trên nhãn dưới đáy camera, không phải QR tải ứng dụng.".to_owned())?;
    Ok(CameraIdentity{device_id})
}

pub fn decode_image(bytes: &[u8]) -> Result<CameraIdentity,String> {
    if bytes.is_empty() || bytes.len()>8*1024*1024 {return Err("Chọn ảnh JPG/PNG không quá 8 MB.".into());}
    let mut reader=image::ImageReader::new(std::io::Cursor::new(bytes)).with_guessed_format().map_err(|_|"Không mở được ảnh QR.")?;
    let mut limits=image::Limits::default();limits.max_image_width=Some(8192);limits.max_image_height=Some(8192);limits.max_alloc=Some(96*1024*1024);reader.limits(limits);
    let image=reader.decode().map_err(|_|"Không đọc được ảnh. Dùng ảnh JPG/PNG rõ nhãn QR.")?.thumbnail(2048,2048).to_luma8();
    let mut prepared=rqrr::PreparedImage::prepare_from_greyscale(image.width() as usize,image.height() as usize,|x,y|image.get_pixel(x as u32,y as u32)[0]);
    let mut identities=std::collections::BTreeSet::new();
    for grid in prepared.detect_grids() {if let Ok((_,text))=grid.decode() {if let Ok(identity)=parse(&text){identities.insert(identity.device_id);}}}
    if identities.len()>1 {return Err("Ảnh có nhiều camera. Chọn ảnh chỉ chứa một nhãn QR.".into());}
    identities.into_iter().next().map(|device_id|CameraIdentity{device_id}).ok_or("Chưa đọc được QR camera. Đưa mã gần hơn và tránh chói sáng.".into())
}

#[cfg(test)] mod tests {
    use super::*;
    #[test] fn parses_only_camera_identity_without_returning_safety_code() {
        for text in ["{SN:ABC12345XYZ6789,SC:FIXTURE1,PID:fixture}",r#"{"SN":"ABC12345XYZ6789","SC":"FIXTURE1"}"#,"ABC12345XYZ6789"] {
            let parsed=parse(text).unwrap();assert_eq!(parsed.device_id,"ABC12345XYZ6789");assert!(!serde_json::to_string(&parsed).unwrap().contains("FIXTURE1"));
        }
        assert!(parse("https://example.org/install-app").is_err());assert!(parse("../../account").is_err());
    }
    #[test] fn decodes_a_real_label_qr_from_a_png() {
        let code=qrcode::QrCode::new("{SN:ABC12345XYZ6789,SC:FIXTURE1}").unwrap();
        let modules=code.width();let scale=8;let size=(modules+8)*scale;
        let mut image=image::GrayImage::from_pixel(size as u32,size as u32,image::Luma([255]));
        for y in 0..modules {for x in 0..modules {if code[(x,y)]==qrcode::Color::Dark {for dy in 0..scale {for dx in 0..scale {image.put_pixel(((x+4)*scale+dx) as u32,((y+4)*scale+dy) as u32,image::Luma([0]));}}}}}
        let mut bytes=std::io::Cursor::new(Vec::new());image.write_to(&mut bytes,image::ImageFormat::Png).unwrap();
        assert_eq!(decode_image(bytes.get_ref()).unwrap().device_id,"ABC12345XYZ6789");assert!(decode_image(b"not an image").is_err());
    }
}
