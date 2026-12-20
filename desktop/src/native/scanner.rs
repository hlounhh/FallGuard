use eframe::egui;
use std::{io::Read, process::{Child,Command,Stdio}, sync::{Arc,Mutex,atomic::{AtomicBool,Ordering}}, time::{Duration,Instant}};

const CAPTURE: &str = include_str!("scanner_capture.py");
pub struct Scanner {
    pub started: Instant,
    pub frame: Arc<Mutex<Option<(u64,egui::ColorImage)>>>,
    pub result: Arc<Mutex<Option<Result<String,String>>>>,
    child: Arc<Mutex<Option<CaptureProcess>>>,
    alive: Arc<AtomicBool>,
}
struct CaptureProcess {
    process:Child,
    #[cfg(windows)] job:Option<crate::process_job::ChildJob>,
}
fn stop(child:&Mutex<Option<CaptureProcess>>) {
    if let Some(mut child)=child.lock().unwrap().take() {
        #[cfg(windows)] drop(child.job.take());
        let _=child.process.kill();let _=child.process.wait();
    }
}
impl Scanner {
    pub fn start(ctx:egui::Context)->Self {
        Self::capture(ctx,CAPTURE)
    }
    fn capture(ctx:egui::Context,script:&str)->Self {
        let script=script.to_owned();
        let scanner=Self {started:Instant::now(),frame:Default::default(),result:Default::default(),child:Default::default(),alive:Arc::new(AtomicBool::new(true))};
        let (frame,result,child,alive)=(scanner.frame.clone(),scanner.result.clone(),scanner.child.clone(),scanner.alive.clone());
        std::thread::spawn(move||{
            let run=||->Result<(),String>{
                let python=crate::resolve_python(&crate::resolve_root()).ok_or("Không mở được camera. Tải ảnh lên.")?;
                let mut command=Command::new(python);
                command.args(["-I","-u","-c",&script]).stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::null());
                #[cfg(windows)] command.creation_flags(0x0800_0000);
                let mut process=command.spawn().map_err(|_|"Không mở được camera. Tải ảnh lên.")?;
                #[cfg(windows)] let job=crate::process_job::ChildJob::attach(process.as_raw_handle());
                let mut output=process.stdout.take().ok_or("Không đọc được camera.")?;
                {
                    let mut slot=child.lock().unwrap();
                    if !alive.load(Ordering::Relaxed) {let _=process.kill();let _=process.wait();return Ok(());}
                    *slot=Some(CaptureProcess{process,#[cfg(windows)] job});
                }
                let mut sequence=0;
                let mut decoded=Instant::now()-Duration::from_secs(1);
                while alive.load(Ordering::Relaxed) {
                    let mut length=[0;4];
                    output.read_exact(&mut length).map_err(|_|"Camera chưa sẵn sàng. Tải ảnh lên.")?;
                    let length=u32::from_be_bytes(length) as usize;
                    if length==0 || length>4*1024*1024 {return Err("Không mở được webcam. Kiểm tra quyền camera hoặc tải ảnh lên.".into());}
                    let mut bytes=vec![0;length];
                    output.read_exact(&mut bytes).map_err(|_|"Mất kết nối webcam.")?;
                    let image=image::load_from_memory(&bytes).map_err(|_|"Không đọc được ảnh camera.")?.to_rgb8();
                    sequence+=1;
                    *frame.lock().unwrap()=Some((sequence,egui::ColorImage::from_rgb([image.width() as usize,image.height() as usize],image.as_raw())));
                    if decoded.elapsed()>=Duration::from_millis(500) {
                        decoded=Instant::now();
                        if let Ok(identity)=crate::imou::qr::decode_image(&bytes) {
                            *result.lock().unwrap()=Some(Ok(identity.device_id));ctx.request_repaint();return Ok(());
                        }
                    }
                    ctx.request_repaint();
                }
                Ok(())
            };
            if let Err(error)=run() {if alive.load(Ordering::Relaxed) {*result.lock().unwrap()=Some(Err(error));}}
            stop(&child);
            ctx.request_repaint();
        });
        scanner
    }
}
impl Drop for Scanner {
    fn drop(&mut self) {
        self.alive.store(false,Ordering::Relaxed);
        stop(&self.child);
    }
}

#[cfg(windows)] use std::os::windows::{process::CommandExt,io::AsRawHandle};

#[cfg(test)] mod tests {
    use super::*;
    use base64::Engine;
    fn png(qr:bool)->Vec<u8> {
        let code=qrcode::QrCode::new("{SN:ABC12345XYZ6789,SC:FIXTURE1}").unwrap();
        let scale=8;let size=(code.width()+8)*scale;
        let mut image=image::GrayImage::from_pixel(size as u32,size as u32,image::Luma([255]));
        if qr {
            for y in 0..code.width() {for x in 0..code.width() {if code[(x,y)]==qrcode::Color::Dark {
                for dy in 0..scale {for dx in 0..scale {image.put_pixel(((x+4)*scale+dx) as u32,((y+4)*scale+dy) as u32,image::Luma([0]));}}
            }}}
        }
        let mut output=std::io::Cursor::new(Vec::new());image.write_to(&mut output,image::ImageFormat::Png).unwrap();output.into_inner()
    }
    fn producer(qr:bool)->String {
        let data=base64::engine::general_purpose::STANDARD.encode(png(qr));
        format!("import base64,sys,struct,time\ndata=base64.b64decode('{data}')\nwhile True:\n sys.stdout.buffer.write(struct.pack('>I',len(data))+data);sys.stdout.buffer.flush();time.sleep(0.2)\n")
    }
    #[test] fn decodes_capture_frames_and_returns_only_device_identity() {
        let scanner=Scanner::capture(egui::Context::default(),&producer(true));
        let started=Instant::now();
        loop {
            if let Some(result)=scanner.result.lock().unwrap().take() {assert_eq!(result.unwrap(),"ABC12345XYZ6789");break;}
            assert!(started.elapsed()<Duration::from_secs(12));std::thread::sleep(Duration::from_millis(30));
        }
        assert!(scanner.frame.lock().unwrap().is_some());
    }
    #[test] fn closing_scanner_terminates_capture_without_waiting_for_more_frames() {
        let scanner=Scanner::capture(egui::Context::default(),&producer(false));
        let started=Instant::now();
        while scanner.frame.lock().unwrap().is_none() {assert!(started.elapsed()<Duration::from_secs(12));std::thread::sleep(Duration::from_millis(30));}
        let child=scanner.child.clone();let alive=scanner.alive.clone();
        let stopped=Instant::now();drop(scanner);
        assert!(stopped.elapsed()<Duration::from_secs(2));assert!(!alive.load(Ordering::Relaxed));assert!(child.lock().unwrap().is_none());
    }
    #[test]
    #[ignore="Requires access to a physical Windows webcam"]
    fn actual_webcam_produces_a_preview() {
        let scanner=Scanner::start(egui::Context::default());let started=Instant::now();
        loop {
            if scanner.frame.lock().unwrap().is_some() {return;}
            if let Some(error)=scanner.result.lock().unwrap().take() {panic!("Webcam unavailable: {error:?}");}
            assert!(started.elapsed()<Duration::from_secs(15),"Webcam did not produce a frame");std::thread::sleep(Duration::from_millis(50));
        }
    }
}
