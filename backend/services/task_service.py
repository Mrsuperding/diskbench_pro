import asyncio
import json
import subprocess
import tempfile
import os
from datetime import datetime, timedelta
from typing import List, Dict, Any, Optional
from sqlalchemy.orm import Session
from sqlalchemy import and_

from core.database import SessionLocal
from core.websocket import socket_manager
from models.task import Task, TaskNode, IOPerformanceData, IOStatData, TaskLog
from models.case import TestCase
from models.node import Node
from services.ssh_service import SSHService

class TaskService:
    def __init__(self, db: Session, socket_manager):
        self.db = db
        self.socket_manager = socket_manager
        self.active_tasks = {}  # 存储正在运行的任务
    
    async def execute_task(self, task_id: int):
        """执行IO测试任务"""
        try:
            # 获取任务信息
            task = self.db.query(Task).filter(Task.id == task_id).first()
            if not task:
                await self._log_error(task_id, "任务不存在")
                return
            
            test_case = task.test_case
            if not test_case:
                await self._log_error(task_id, "测试用例不存在")
                return
            
            task_nodes = self.db.query(TaskNode).filter(TaskNode.task_id == task_id).all()
            if not task_nodes:
                await self._log_error(task_id, "任务没有配置节点")
                return
            
            # 标记任务为运行中
            self.active_tasks[task_id] = {
                "start_time": datetime.utcnow(),
                "nodes": {},
                "should_stop": False
            }
            
            await self._log_info(task_id, f"开始执行任务: {task.task_name}")
            await self._log_info(task_id, f"使用测试用例: {test_case.case_name}")
            await self._log_info(task_id, f"目标节点数: {len(task_nodes)}")
            
            # 并行执行所有节点的测试
            tasks = []
            for task_node in task_nodes:
                node_task = asyncio.create_task(
                    self._execute_node_task(task_id, task_node.id)
                )
                tasks.append(node_task)
            
            # 等待所有节点任务完成
            await asyncio.gather(*tasks, return_exceptions=True)
            
            # 更新任务状态
            await self._finalize_task(task_id)
            
        except Exception as e:
            await self._log_error(task_id, f"任务执行失败: {str(e)}")
            await self._update_task_status(task_id, "failed")
        finally:
            # 清理活跃任务记录
            if task_id in self.active_tasks:
                del self.active_tasks[task_id]
    
    async def _execute_node_task(self, task_id: int, task_node_id: int):
        """在单个节点上执行测试任务"""
        try:
            task_node = self.db.query(TaskNode).filter(TaskNode.id == task_node_id).first()
            if not task_node:
                await self._log_error(task_id, f"任务节点 {task_node_id} 不存在")
                return
            
            node = task_node.node
            partition = task_node.partition
            task = task_node.task
            test_case = task.test_case
            
            await self._log_info(task_id, f"开始在节点 {node.node_name} 上执行测试")
            
            # 测试节点连接
            ssh_service = SSHService()
            is_connected = await ssh_service.test_connection(
                host=node.host,
                port=node.port,
                username=node.username,
                password=node.password,
                private_key=node.private_key
            )
            
            if not is_connected:
                await self._log_error(task_id, f"节点 {node.node_name} 连接失败")
                await self._update_task_node_status(task_node_id, "failed", "SSH连接失败")
                return
            
            # 建立SSH连接
            connected = await ssh_service.connect(
                host=node.host,
                port=node.port,
                username=node.username,
                password=node.password,
                private_key=node.private_key
            )
            
            if not connected:
                await self._log_error(task_id, f"节点 {node.node_name} SSH连接失败")
                await self._update_task_node_status(task_node_id, "failed", "SSH连接失败")
                return
            
            # 生成本地临时脚本文件
            fio_command = test_case.generate_fio_command(f"{partition.mount_point}/fio_test_file")
            
            # 创建监控任务
            monitor_task = asyncio.create_task(
                self._monitor_node_performance(task_id, task_node_id, ssh_service)
            )
            
            # 执行FIO测试
            await self._execute_fio_test(
                task_id, task_node_id, ssh_service, fio_command, partition.mount_point
            )
            
            # 停止监控
            monitor_task.cancel()
            try:
                await monitor_task
            except asyncio.CancelledError:
                pass
            
            # 更新节点状态
            await self._update_task_node_status(task_node_id, "completed")
            
            await self._log_info(task_id, f"节点 {node.node_name} 测试完成")
            
        except Exception as e:
            await self._log_error(task_id, f"节点 {task_node.node.node_name if task_node else task_node_id} 测试失败: {str(e)}")
            await self._update_task_node_status(task_node_id, "failed", str(e))
    
    async def _execute_fio_test(self, task_id: int, task_node_id: int, ssh_service: SSHService, 
                              fio_command: str, mount_point: str):
        """执行FIO测试命令"""
        try:
            # 检查FIO是否安装
            check_cmd = "which fio || echo 'fio not found'"
            result = await ssh_service.execute_command(check_cmd)
            
            if result.get("stdout", "").strip() == "fio not found":
                raise Exception("FIO未在远程节点上安装")
            
            # 创建测试目录（如果不存在）
            mkdir_cmd = f"mkdir -p {mount_point}"
            await ssh_service.execute_command(mkdir_cmd)
            
            # 执行FIO测试
            await self._log_info(task_id, f"执行FIO命令: {fio_command}")
            
            result = await ssh_service.execute_command(fio_command)
            
            if not result.get("success"):
                error_msg = result.get("stderr", "Unknown error")
                raise Exception(f"FIO执行失败: {error_msg}")
            
            # 解析FIO输出
            fio_output = result.get("stdout", "")
            await self._parse_fio_results(task_id, task_node_id, fio_output)
            
        except Exception as e:
            raise Exception(f"FIO测试执行失败: {str(e)}")
    
    async def _monitor_node_performance(self, task_id: int, task_node_id: int, ssh_service: SSHService):
        """监控节点性能"""
        try:
            while True:
                if task_id in self.active_tasks and self.active_tasks[task_id]["should_stop"]:
                    break
                
                # 获取iostat数据
                iostat_cmd = "iostat -x 1 2 | tail -n +4"
                result = await ssh_service.execute_command(iostat_cmd)
                
                if result.get("success"):
                    await self._parse_iostat_output(task_id, task_node_id, result.get("stdout", ""))
                
                # 获取CPU和内存使用
                cpu_mem_cmd = "top -bn1 | grep 'Cpu(s)' && free -m | grep 'Mem:'"
                result = await ssh_service.execute_command(cpu_mem_cmd)
                
                if result.get("success"):
                    await self._parse_system_stats(task_id, task_node_id, result.get("stdout", ""))
                
                # 等待5秒
                await asyncio.sleep(5)
                
        except asyncio.CancelledError:
            pass
        except Exception as e:
            await self._log_warning(task_id, f"性能监控错误: {str(e)}")
    
    async def _parse_fio_results(self, task_id: int, task_node_id: int, fio_output: str):
        """解析FIO输出结果"""
        try:
            # FIO JSON格式输出解析
            import json
            results = json.loads(fio_output)
            
            job = results.get("jobs", [{}])[0]
            
            # 提取性能指标
            read_stats = job.get("read", {})
            write_stats = job.get("write", {})
            
            # 计算总体性能
            total_iops = (read_stats.get("iops", 0) + write_stats.get("iops", 0))
            total_bw = (read_stats.get("bw", 0) + write_stats.get("bw", 0)) / 1024  # 转换为MB/s
            avg_latency = (read_stats.get("lat", {}).get("mean", 0) + write_stats.get("lat", {}).get("mean", 0)) / 2 / 1000  # 转换为ms
            
            # 更新任务节点统计
            task_node = self.db.query(TaskNode).filter(TaskNode.id == task_node_id).first()
            if task_node:
                task_node.iops = total_iops
                task_node.bandwidth = total_bw
                task_node.latency = avg_latency
                task_node.io_ops = read_stats.get("total_ios", 0) + write_stats.get("total_ios", 0)
                
                # 添加性能数据记录
                performance_data = IOPerformanceData(
                    task_node_id=task_node_id,
                    iops=total_iops,
                    bandwidth=total_bw,
                    latency=avg_latency,
                    read_iops=read_stats.get("iops", 0),
                    write_iops=write_stats.get("iops", 0),
                    read_bw=read_stats.get("bw", 0) / 1024,
                    write_bw=write_stats.get("bw", 0) / 1024,
                    read_lat=read_stats.get("lat", {}).get("mean", 0) / 1000,
                    write_lat=write_stats.get("lat", {}).get("mean", 0) / 1000
                )
                
                self.db.add(performance_data)
                self.db.commit()
                
                # 通过WebSocket发送实时数据
                await self.socket_manager.broadcast_to_task(str(task_id), "performance_update", {
                    "task_node_id": task_node_id,
                    "node_name": task_node.node.node_name,
                    "iops": total_iops,
                    "bandwidth": total_bw,
                    "latency": avg_latency,
                    "timestamp": datetime.utcnow().isoformat()
                })
            
        except Exception as e:
            await self._log_warning(task_id, f"解析FIO结果失败: {str(e)}")
    
    async def _parse_iostat_output(self, task_id: int, task_node_id: int, iostat_output: str):
        """解析iostat输出"""
        try:
            lines = iostat_output.strip().split('\n')
            for line in lines:
                if line.startswith('Device') or not line.strip():
                    continue
                
                parts = line.split()
                if len(parts) >= 7:
                    device = parts[0]
                    if device.startswith('sd') or device.startswith('hd') or device.startswith('nvme'):
                        # 解析iostat数据
                        tps = float(parts[1]) if parts[1] != '0.00' else 0
                        kB_read_s = float(parts[2]) if parts[2] != '0.00' else 0
                        kB_wrtn_s = float(parts[3]) if parts[3] != '0.00' else 0
                        
                        # 保存iostat数据
                        iostat_data = IOStatData(
                            task_node_id=task_node_id,
                            device=device,
                            tps=tps,
                            kB_read_s=kB_read_s,
                            kB_wrtn_s=kB_wrtn_s
                        )
                        
                        self.db.add(iostat_data)
            
            self.db.commit()
            
        except Exception as e:
            await self._log_warning(task_id, f"解析iostat输出失败: {str(e)}")
    
    async def _parse_system_stats(self, task_id: int, task_node_id: int, system_output: str):
        """解析系统状态信息"""
        try:
            lines = system_output.strip().split('\n')
            cpu_usage = 0
            memory_usage = 0
            
            for line in lines:
                if 'Cpu(s):' in line:
                    # 解析CPU使用率
                    parts = line.split()
                    if len(parts) >= 2:
                        cpu_idle = float(parts[7].replace('%id,', ''))
                        cpu_usage = 100 - cpu_idle
                elif 'Mem:' in line:
                    # 解析内存使用率
                    parts = line.split()
                    if len(parts) >= 7:
                        total_mem = float(parts[1])
                        used_mem = float(parts[2])
                        memory_usage = (used_mem / total_mem) * 100
            
            # 更新最新的性能数据记录
            latest_performance = self.db.query(IOPerformanceData).filter(
                IOPerformanceData.task_node_id == task_node_id
            ).order_by(IOPerformanceData.timestamp.desc()).first()
            
            if latest_performance:
                latest_performance.cpu_usage = cpu_usage
                latest_performance.memory_usage = memory_usage
                self.db.commit()
                
        except Exception as e:
            await self._log_warning(task_id, f"解析系统状态失败: {str(e)}")
    
    async def _finalize_task(self, task_id: int):
        """完成任务执行"""
        try:
            task = self.db.query(Task).filter(Task.id == task_id).first()
            if not task:
                return
            
            # 计算任务统计信息
            task_nodes = self.db.query(TaskNode).filter(TaskNode.task_id == task_id).all()
            
            total_iops = 0
            total_latency = 0
            total_bw = 0
            total_io_ops = 0
            completed_nodes = 0
            
            for task_node in task_nodes:
                if task_node.status == "completed":
                    total_iops += task_node.iops or 0
                    total_latency += task_node.latency or 0
                    total_bw += task_node.bandwidth or 0
                    total_io_ops += task_node.io_ops or 0
                    completed_nodes += 1
            
            # 更新任务统计
            task.end_time = datetime.utcnow()
            task.duration = int((task.end_time - task.start_time).total_seconds()) if task.start_time else 0
            task.total_io_ops = total_io_ops
            
            if completed_nodes > 0:
                task.avg_iops = total_iops / completed_nodes
                task.avg_latency = total_latency / completed_nodes
                task.avg_bw = total_bw / completed_nodes
            
            # 确定最终状态
            failed_nodes = sum(1 for tn in task_nodes if tn.status == "failed")
            cancelled_nodes = sum(1 for tn in task_nodes if tn.status == "cancelled")
            
            if failed_nodes == len(task_nodes):
                task.status = "failed"
            elif cancelled_nodes > 0:
                task.status = "cancelled"
            else:
                task.status = "completed"
            
            self.db.commit()
            
            # 记录完成日志
            await self._log_info(task_id, f"任务 {task.task_name} 执行完成，状态: {task.status}")
            
            # WebSocket通知
            await self.socket_manager.broadcast_to_task(str(task_id), "task_completed", {
                "task_id": task_id,
                "task_name": task.task_name,
                "status": task.status,
                "duration": task.duration,
                "avg_iops": float(task.avg_iops),
                "avg_latency": float(task.avg_latency),
                "avg_bw": float(task.avg_bw),
                "end_time": task.end_time.isoformat()
            })
            
        except Exception as e:
            await self._log_error(task_id, f"完成任务时出错: {str(e)}")
            await self._update_task_status(task_id, "failed")
    
    async def _update_task_status(self, task_id: int, status: str):
        """更新任务状态"""
        try:
            task = self.db.query(Task).filter(Task.id == task_id).first()
            if task:
                task.status = status
                task.updated_at = datetime.utcnow()
                self.db.commit()
        except Exception as e:
            print(f"更新任务状态失败: {e}")
    
    async def _update_task_node_status(self, task_node_id: int, status: str, error_message: str = None):
        """更新任务节点状态"""
        try:
            task_node = self.db.query(TaskNode).filter(TaskNode.id == task_node_id).first()
            if task_node:
                task_node.status = status
                if error_message:
                    task_node.error_message = error_message
                
                if status == "completed":
                    task_node.end_time = datetime.utcnow()
                    if task_node.start_time:
                        task_node.duration = int((task_node.end_time - task_node.start_time).total_seconds())
                
                self.db.commit()
        except Exception as e:
            print(f"更新任务节点状态失败: {e}")
    
    async def _log_info(self, task_id: int, message: str, source: str = "system"):
        """记录信息日志"""
        await self._add_log(task_id, "info", message, source)
    
    async def _log_warning(self, task_id: int, message: str, source: str = "system"):
        """记录警告日志"""
        await self._add_log(task_id, "warning", message, source)
    
    async def _log_error(self, task_id: int, message: str, source: str = "system"):
        """记录错误日志"""
        await self._add_log(task_id, "error", message, source)
    
    async def _add_log(self, task_id: int, level: str, message: str, source: str):
        """添加日志记录"""
        try:
            log_entry = TaskLog(
                task_id=task_id,
                log_level=level,
                message=message,
                source=source
            )
            self.db.add(log_entry)
            self.db.commit()
            
            # WebSocket实时日志
            await self.socket_manager.broadcast_to_task(str(task_id), "log_update", {
                "level": level,
                "message": message,
                "source": source,
                "timestamp": datetime.utcnow().isoformat()
            })
            
        except Exception as e:
            print(f"添加日志失败: {e}")
    
    def stop_task(self, task_id: int):
        """停止任务"""
        if task_id in self.active_tasks:
            self.active_tasks[task_id]["should_stop"] = True
            return True
        return False