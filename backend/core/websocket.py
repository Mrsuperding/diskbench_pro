from fastapi_socketio import SocketManager
from fastapi import FastAPI
import socketio
from typing import Dict, Set
import json
import asyncio
from datetime import datetime

class WebSocketManager:
    def __init__(self):
        self.sio = socketio.AsyncServer(
            async_mode='asgi',
            cors_allowed_origins='*',
            logger=True,
            engineio_logger=True
        )
        self.sm = None
        
        # 存储连接的用户信息
        self.connected_users: Dict[str, dict] = {}
        # 存储用户房间
        self.user_rooms: Dict[str, Set[str]] = {}
        
    def mount_to_app(self, app: FastAPI):
        """挂载到FastAPI应用"""
        self.sm = SocketManager(app=app, socketio_server=self.sio)
        self._register_events()
    
    def _register_events(self):
        """注册Socket.IO事件"""
        
        @self.sio.event
        async def connect(sid, environ, auth):
            """客户端连接事件"""
            print(f"Client connected: {sid}")
            
            # 验证用户身份
            if auth and isinstance(auth, dict):
                user_id = auth.get('user_id')
                username = auth.get('username')
                if user_id and username:
                    self.connected_users[sid] = {
                        'user_id': user_id,
                        'username': username,
                        'connected_at': datetime.now().isoformat()
                    }
                    
                    # 加入用户房间
                    await self.sio.enter_room(sid, f"user_{user_id}")
                    
                    # 发送连接确认
                    await self.sio.emit('connected', {
                        'message': 'Connected successfully',
                        'sid': sid,
                        'timestamp': datetime.now().isoformat()
                    }, to=sid)
                    
                    print(f"User {username} ({user_id}) connected with SID: {sid}")
            else:
                print(f"Anonymous client connected: {sid}")
        
        @self.sio.event
        async def disconnect(sid):
            """客户端断开连接事件"""
            print(f"Client disconnected: {sid}")
            
            # 清理用户信息
            if sid in self.connected_users:
                user_info = self.connected_users[sid]
                print(f"User {user_info.get('username')} disconnected")
                del self.connected_users[sid]
        
        @self.sio.event
        async def join_task_monitor(sid, data):
            """加入任务监控房间"""
            task_id = data.get('task_id')
            if task_id:
                room_name = f"task_{task_id}"
                await self.sio.enter_room(sid, room_name)
                
                # 发送确认消息
                await self.sio.emit('joined_task_monitor', {
                    'task_id': task_id,
                    'message': f'Joined monitoring for task {task_id}'
                }, to=sid)
                
                print(f"Client {sid} joined task monitoring room: {room_name}")
        
        @self.sio.event
        async def leave_task_monitor(sid, data):
            """离开任务监控房间"""
            task_id = data.get('task_id')
            if task_id:
                room_name = f"task_{task_id}"
                await self.sio.leave_room(sid, room_name)
                
                await self.sio.emit('left_task_monitor', {
                    'task_id': task_id,
                    'message': f'Left monitoring for task {task_id}'
                }, to=sid)
        
        @self.sio.event
        async def broadcast_task_update(sid, data):
            """广播任务更新"""
            task_id = data.get('task_id')
            if task_id:
                room_name = f"task_{task_id}"
                
                # 添加时间戳
                data['timestamp'] = datetime.now().isoformat()
                data['from_sid'] = sid
                
                # 向房间内的所有客户端广播
                await self.sio.emit('task_update', data, room=room_name, skip_sid=sid)
        
        @self.sio.event
        async def performance_data(sid, data):
            """处理性能数据"""
            task_id = data.get('task_id')
            if task_id:
                room_name = f"task_{task_id}"
                
                # 添加元数据
                data['timestamp'] = datetime.now().isoformat()
                data['type'] = 'performance'
                
                # 广播性能数据
                await self.sio.emit('performance_update', data, room=room_name)
        
        @self.sio.event
        async def system_status(sid, data):
            """系统状态更新"""
            # 广播给所有连接的客户端
            data['timestamp'] = datetime.now().isoformat()
            await self.sio.emit('system_status_update', data)
    
    async def broadcast_to_task(self, task_id: str, event: str, data: dict):
        """向特定任务房间广播消息"""
        room_name = f"task_{task_id}"
        data['timestamp'] = datetime.now().isoformat()
        await self.sio.emit(event, data, room=room_name)
    
    async def broadcast_to_user(self, user_id: str, event: str, data: dict):
        """向特定用户房间广播消息"""
        room_name = f"user_{user_id}"
        data['timestamp'] = datetime.now().isoformat()
        await self.sio.emit(event, data, room=room_name)
    
    async def broadcast_global(self, event: str, data: dict):
        """全局广播消息"""
        data['timestamp'] = datetime.now().isoformat()
        await self.sio.emit(event, data)
    
    def get_connected_clients(self) -> Dict[str, dict]:
        """获取所有连接的客户端信息"""
        return self.connected_users.copy()
    
    def get_client_count(self) -> int:
        """获取连接客户端数量"""
        return len(self.connected_users)

# 创建全局WebSocket管理器实例
socket_manager = WebSocketManager()