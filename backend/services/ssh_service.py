import paramiko
import asyncio
import json
from typing import Optional, Dict, List, Any
from io import StringIO

class SSHService:
    def __init__(self):
        self.client = None
        self.connected = False
    
    async def test_connection(self, host: str, port: int, username: str, 
                            password: Optional[str] = None, 
                            private_key: Optional[str] = None,
                            timeout: int = 10) -> bool:
        """测试SSH连接"""
        try:
            client = paramiko.SSHClient()
            client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            
            # 异步执行连接操作
            loop = asyncio.get_event_loop()
            
            if private_key:
                # 使用私钥连接
                key_file = StringIO(private_key)
                pkey = paramiko.RSAKey.from_private_key(key_file)
                await loop.run_in_executor(
                    None, 
                    client.connect,
                    host, port, username,
                    pkey=pkey,
                    timeout=timeout
                )
            else:
                # 使用密码连接
                await loop.run_in_executor(
                    None,
                    client.connect,
                    host, port, username, password,
                    timeout=timeout
                )
            
            # 测试执行命令
            stdin, stdout, stderr = await loop.run_in_executor(
                None, client.exec_command, "echo 'connection test'"
            )
            
            result = stdout.read().decode().strip()
            client.close()
            
            return result == "connection test"
            
        except Exception as e:
            print(f"SSH connection test failed: {e}")
            if client:
                client.close()
            return False
    
    async def connect(self, host: str, port: int, username: str,
                     password: Optional[str] = None,
                     private_key: Optional[str] = None) -> bool:
        """建立SSH连接"""
        try:
            self.client = paramiko.SSHClient()
            self.client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            
            loop = asyncio.get_event_loop()
            
            if private_key:
                key_file = StringIO(private_key)
                pkey = paramiko.RSAKey.from_private_key(key_file)
                await loop.run_in_executor(
                    None,
                    self.client.connect,
                    host, port, username,
                    pkey=pkey
                )
            else:
                await loop.run_in_executor(
                    None,
                    self.client.connect,
                    host, port, username, password
                )
            
            self.connected = True
            return True
            
        except Exception as e:
            print(f"SSH connection failed: {e}")
            self.connected = False
            if self.client:
                self.client.close()
            return False
    
    async def execute_command(self, command: str) -> Dict[str, Any]:
        """执行远程命令"""
        if not self.connected or not self.client:
            return {"error": "Not connected", "success": False}
        
        try:
            loop = asyncio.get_event_loop()
            stdin, stdout, stderr = await loop.run_in_executor(
                None, self.client.exec_command, command
            )
            
            stdout_data = stdout.read().decode()
            stderr_data = stderr.read().decode()
            exit_status = stdout.channel.recv_exit_status()
            
            return {
                "stdout": stdout_data,
                "stderr": stderr_data,
                "exit_status": exit_status,
                "success": exit_status == 0
            }
            
        except Exception as e:
            return {"error": str(e), "success": False}
    
    async def get_system_info(self) -> Dict[str, Any]:
        """获取系统信息"""
        system_info = {}
        
        # 获取操作系统信息
        os_result = await self.execute_command("uname -a")
        if os_result["success"]:
            system_info["os_info"] = os_result["stdout"].strip()
        
        # 获取CPU信息
        cpu_result = await self.execute_command("lscpu | grep 'Model name'")
        if cpu_result["success"]:
            system_info["cpu_info"] = cpu_result["stdout"].strip()
        else:
            # 备选方案
            cpu_result = await self.execute_command("cat /proc/cpuinfo | grep 'model name' | head -1")
            if cpu_result["success"]:
                system_info["cpu_info"] = cpu_result["stdout"].strip()
        
        # 获取内存信息
        mem_result = await self.execute_command("free -h | grep 'Mem:'")
        if mem_result["success"]:
            system_info["memory_info"] = mem_result["stdout"].strip()
        
        # 获取磁盘信息
        disk_result = await self.execute_command("df -h | grep -E '^/dev'")
        if disk_result["success"]:
            system_info["disk_info"] = disk_result["stdout"].strip()
        
        return system_info
    
    async def get_disk_partitions(self) -> List[Dict[str, Any]]:
        """获取磁盘分区信息"""
        partitions = []
        
        # 使用lsblk获取分区信息
        command = "lsblk -o NAME,FSTYPE,SIZE,MOUNTPOINT,TYPE -J"
        result = await self.execute_command(command)
        
        if result["success"]:
            try:
                data = json.loads(result["stdout"])
                blockdevices = data.get("blockdevices", [])
                
                for device in blockdevices:
                    if device.get("type") == "disk":
                        # 处理分区
                        for child in device.get("children", []):
                            if child.get("mountpoint"):
                                # 获取更详细的磁盘使用信息
                                mountpoint = child["mountpoint"]
                                df_command = f"df -B1 {mountpoint} | tail -1"
                                df_result = await self.execute_command(df_command)
                                
                                if df_result["success"]:
                                    df_parts = df_result["stdout"].split()
                                    if len(df_parts) >= 4:
                                        total_size = int(df_parts[1]) // (1024 * 1024)  # 转换为MB
                                        available_size = int(df_parts[3]) // (1024 * 1024)  # 转换为MB
                                        
                                        partitions.append({
                                            "device": f"/dev/{child['name']}",
                                            "fstype": child.get("fstype", ""),
                                            "mountpoint": mountpoint,
                                            "total_size_mb": total_size,
                                            "available_size_mb": available_size,
                                            "used_percentage": round(((total_size - available_size) / total_size) * 100, 2) if total_size > 0 else 0
                                        })
                
            except json.JSONDecodeError:
                pass
        
        # 如果lsblk失败，使用df命令
        if not partitions:
            df_result = await self.execute_command("df -B1 | grep -E '^/dev'")
            if df_result["success"]:
                lines = df_result["stdout"].strip().split('\n')
                for line in lines:
                    parts = line.split()
                    if len(parts) >= 6:
                        device = parts[0]
                        total_size = int(parts[1]) // (1024 * 1024)  # 转换为MB
                        available_size = int(parts[3]) // (1024 * 1024)  # 转换为MB
                        mountpoint = parts[5]
                        
                        partitions.append({
                            "device": device,
                            "fstype": "",
                            "mountpoint": mountpoint,
                            "total_size_mb": total_size,
                            "available_size_mb": available_size,
                            "used_percentage": round(((total_size - available_size) / total_size) * 100, 2) if total_size > 0 else 0
                        })
        
        return partitions
    
    async def get_iostat_data(self, interval: int = 1, count: int = 1) -> List[Dict[str, Any]]:
        """获取iostat数据"""
        iostat_data = []
        
        command = f"iostat -x {interval} {count} | grep -E '^[a-zA-Z]'"